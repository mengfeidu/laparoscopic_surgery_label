#!/usr/bin/env python3
"""Simple two-stage VLM baseline simulator producing pred_case.json from sanitized frames."""

from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import io
import json
import math
from pathlib import Path
import sys
import time
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageStat

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from api_client import ChatCompletionClient, DEFAULT_MODEL, REPO_ROOT
from cholect50_metrics import DEFAULT_CHOLECT50_SPEC_PATH, load_cholect50_spec, resolve_cholect50_split
from cli_progress import ProgressBar, log_banner, log_step


DEFAULT_GT_ROOT = REPO_ROOT / "benchmark" / "gt_formatted"

# Strictly allow-listed fields from frames manifest to prevent any GT leakage.
ALLOWED_FRAME_KEYS = ("video_id", "sample_idx", "image_path", "width", "height", "source_frame", "local_sec")
REQUIRED_FRAME_KEYS = ("video_id", "sample_idx", "image_path", "width", "height", "local_sec")

# Same 32s / stride protocol; only packing changes. 4×4 tiles stay at the
# historical baseline size (384×216). 2×2 uses larger cells and 8×8 smaller
# cells so each contact sheet stays near the 4×4 canvas (about 1536px wide).
GRID_LAYOUTS: dict[str, dict[str, int]] = {
    "2x2": {"columns": 2, "frames_per_sheet": 4, "tile_width": 640, "tile_height": 360},
    "4x4": {"columns": 4, "frames_per_sheet": 16, "tile_width": 384, "tile_height": 216},
    "8x8": {"columns": 8, "frames_per_sheet": 64, "tile_width": 192, "tile_height": 108},
}


def load_sanitized_case_metadata(case_dir: Path) -> dict[str, Any]:
    """Read strictly non-GT dataset index metadata for the requested case."""
    idx_path = case_dir.parent / "dataset_index.json"
    entry: dict[str, Any] = {}
    if idx_path.is_file():
        idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
        found = next((c for c in idx_data.get("cases", []) if c["case_id"] == case_dir.name), None)
        if found:
            entry = found

    manifest_rel = entry.get("frames_manifest_file")
    if manifest_rel:
        manifest_path = case_dir.parent / manifest_rel
    elif (case_dir / "gt_frames_5hz.jsonl").is_file():
        manifest_path = case_dir / "gt_frames_5hz.jsonl"
    elif (case_dir / "gt_frames_1hz.jsonl").is_file():
        manifest_path = case_dir / "gt_frames_1hz.jsonl"
    else:
        candidates = sorted(case_dir.glob("gt_frames_*hz.jsonl"))
        manifest_path = candidates[0] if candidates else case_dir / "gt_frames_5hz.jsonl"

    sampling_hz = int(entry.get("sampling_hz") or (1 if "1hz" in manifest_path.name else 5))
    return {
        "procedure_name_zh": entry.get("procedure_name_zh"),
        "benchmark_mode": str(entry.get("benchmark_mode", "clinical")),
        "sampling_hz": sampling_hz,
        "manifest_path": manifest_path,
    }


def load_sanitized_case_inputs(
    case_dir: Path,
    target_videos: list[str],
    provide_procedure_name: bool = True,
) -> tuple[str | None, dict[str, list[dict[str, Any]]]]:
    """Load ONLY sanitized frame paths/timestamps and optional procedure name prior."""
    meta = load_sanitized_case_metadata(case_dir)
    procedure_name_zh: str | None = meta["procedure_name_zh"] if provide_procedure_name else None
    manifest_path: Path = meta["manifest_path"]
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing frames manifest: {manifest_path}")

    target_set = set(target_videos)
    frames_by_vid: dict[str, list[dict[str, Any]]] = {v: [] for v in target_videos}

    with manifest_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            raw = json.loads(line)
            vid = raw.get("video_id")
            if vid not in target_set:
                continue
            sanitized = {k: raw[k] for k in REQUIRED_FRAME_KEYS}
            if "source_frame" in raw:
                sanitized["source_frame"] = raw["source_frame"]
            frames_by_vid[vid].append(sanitized)

    for vid in target_videos:
        if not frames_by_vid[vid]:
            raise ValueError(f"No frames found for {vid} in {manifest_path}")
        frames_by_vid[vid].sort(key=lambda r: int(r["sample_idx"]))
    return procedure_name_zh, frames_by_vid


def _is_black_frame(img_path: Path, threshold: float = 3.0) -> bool:
    """Detect extra-abdominal censored RGB(0,0,0) privacy frames cheaply."""
    try:
        with Image.open(img_path) as im:
            thumb = im.convert("L").resize((64, 36))
            mean_val = ImageStat.Stat(thumb).mean[0]
            return mean_val < threshold
    except Exception:
        return False


def build_contact_sheet(
    case_dir: Path,
    frame_rows: list[dict[str, Any]],
    columns: int = 4,
    tile_width: int = 384,
    tile_height: int = 216,
) -> bytes:
    """Assemble pure 5 Hz frames into a labeled contact sheet in memory."""
    cols = min(columns, len(frame_rows))
    rows = math.ceil(len(frame_rows) / cols)
    banner_h = 24
    sheet = Image.new("RGB", (cols * tile_width, rows * (tile_height + banner_h)), "#101820")
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.load_default(size=14)
    except TypeError:
        font = ImageFont.load_default()

    for i, f_row in enumerate(frame_rows):
        with Image.open(case_dir / f_row["image_path"]) as im:
            rgb = im.convert("RGB")
            rgb.thumbnail((tile_width, tile_height), Image.Resampling.LANCZOS)
            x = (i % cols) * tile_width
            y = (i // cols) * (tile_height + banner_h)
            sheet.paste(rgb, (x, y + banner_h))
            draw.text(
                (x + 4, y + 3),
                f"t={float(f_row['local_sec']):.1f}s (#{f_row['sample_idx']})",
                fill="white",
                font=font,
            )
    buf = io.BytesIO()
    sheet.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def _observe_window(
    case_dir: Path,
    video_id: str,
    window_idx: int,
    win_start: float,
    win_end: float,
    win_frames: list[dict[str, Any]],
    procedure_name_zh: str | None,
    client: ChatCompletionClient,
    model: str,
    cache_dir: Path,
    grid_name: str = "4x4",
    frames_per_sheet: int = 16,
    columns: int = 4,
    tile_width: int = 384,
    tile_height: int = 216,
    emit_actions: bool = False,
    skip_black_frames: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run Stage-1 VLM observation on one temporal window."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    act_suffix = "_act" if emit_actions else ""
    cache_file = cache_dir / f"{video_id}_W{window_idx:03d}_{grid_name}{act_suffix}.json"
    if cache_file.is_file():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        return cached["result"], {**cached.get("usage", {}), "cache_hit": True}

    active_frames = win_frames
    if skip_black_frames:
        non_black = [f for f in win_frames if not _is_black_frame(case_dir / f["image_path"])]
        if not non_black:
            empty_res = {
                "window_summary_zh": "体外黑屏隐私画面，无腹腔内手术操作。",
                "sub_segments": [
                    {
                        "start_sec": round(win_start, 2),
                        "end_sec": round(win_end, 2),
                        "phase_name_zh": "术野间隙/体外视野",
                        "description_zh": "画面为腹腔外黑屏隐私帧，未见器械与组织操作。",
                    }
                ],
                "actions": [],
                "key_events": [],
            }
            cache_file.write_text(
                json.dumps({"result": empty_res, "usage": {}}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            return empty_res, {"cache_hit": False, "prompt_tokens": 0, "completion_tokens": 0}
        active_frames = non_black

    proc_line = f"本手术术式名称为「{procedure_name_zh}」。\n" if procedure_name_zh else ""
    action_instr = ""
    action_schema = ""
    if emit_actions:
        action_instr = (
            "5. 同时在 actions 数组中列出本时间窗内观察到的主要器械-动作-目标三要素区间（同一时间允许双手多个器械并行操作；"
            "必须明确拆分为 instrument 器械、verb 动作动词、target 解剖目标三个短词字段，看不清或纯静态未操作则不写）。\n"
        )
        action_schema = ', "actions": [{"start_sec": 0.0, "end_sec": 12.0, "instrument": "抓钳", "verb": "抓持", "target": "胆囊"}]'

    sys_prompt = (
        "你是腹腔镜临床手术视频标注助手。请按时间顺序逐格仔细阅读提供的手术视频画面拼图（每格顶部标注了本段视频播放秒数 t）。\n"
        f"{proc_line}"
        "任务：将本时间窗切分为连续、客观、准确的手术阶段/子步骤区间，并给出清晰规范的临床操作描述。\n"
        "关键判读要求：\n"
        "1. 精确辨认画面中的工作器械（如：单极电钩、双极电凝、分离钳、抓钳、血管夹/生物夹/施夹器、腔镜剪刀、吸引器、纱布、取物袋、操作套管等）。\n"
        "2. 精确辨认直接作用的解剖目标（如：胆囊动脉、胆囊管、胆总管、胆囊、肝脏/胆囊床、小静脉、腹壁戳孔等），不确定的管道不要强行瞎猜。\n"
        "3. 严格区分「仅夹闭尚未剪断」与「夹闭后用剪刀/电钩实质离断」；注意记录施夹位置（近端/远端）及可见夹子数量；记录出血止血、纱布压迫或大量排烟。\n"
        "4. sub_segments 必须按时间升序且连续覆盖本窗，起止秒数落在窗口范围内。\n"
        f"{action_instr}"
        "只输出一个合法 JSON 对象：\n"
        '{"window_summary_zh": "...", "sub_segments": [{"start_sec": 0.0, "end_sec": 32.0, "phase_name_zh": "...", "description_zh": "..."}]'
        f'{action_schema}, "key_events": []}}'
    )

    groups = [active_frames[i : i + frames_per_sheet] for i in range(0, len(active_frames), frames_per_sheet)]
    content: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                f"视频 {video_id}，当前窗口范围 [{win_start:.1f}s, {win_end:.1f}s)，"
                f"共 {len(active_frames)} 张有效帧，组成 {len(groups)} 张 {grid_name} 拼图"
                "（从左到右、从上到下阅读）。"
            ),
        }
    ]
    for group in groups:
        jpg_bytes = build_contact_sheet(
            case_dir,
            group,
            columns=columns,
            tile_width=tile_width,
            tile_height=tile_height,
        )
        content.append({
            "type": "text",
            "text": f"拼图组（{float(group[0]['local_sec']):.1f}s – {float(group[-1]['local_sec']):.1f}s，共 {len(group)} 帧）：",
        })
        content.append({
            "type": "image_url",
            "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(jpg_bytes).decode("ascii"),
                "detail": "high",
            },
        })

    def validate_win(parsed: dict[str, Any]) -> dict[str, Any]:
        subs = parsed.get("sub_segments")
        if not isinstance(subs, list) or not subs:
            raise ValueError("Missing non-empty 'sub_segments' list")
        for seg in subs:
            s = float(seg["start_sec"])
            e = float(seg["end_sec"])
            if not (s < e):
                raise ValueError(f"Invalid sub_segment time order: {s} >= {e}")
            if not str(seg.get("phase_name_zh", "")).strip():
                raise ValueError("Empty phase_name_zh")
            if not str(seg.get("description_zh", "")).strip():
                raise ValueError("Empty description_zh")
        if emit_actions:
            acts = parsed.get("actions")
            if not isinstance(acts, list):
                raise ValueError("Missing 'actions' list")
            for act in acts:
                if not isinstance(act, dict):
                    raise ValueError("Action item must be dict")
                as_s = float(act["start_sec"])
                as_e = float(act["end_sec"])
                if not (as_s < as_e):
                    raise ValueError(f"Invalid action interval [{as_s}, {as_e}]")
                for k in ("instrument", "verb", "target"):
                    if not isinstance(act.get(k), str) or not act[k].strip():
                        raise ValueError(f"Action missing non-empty {k!r}")
        return parsed

    messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": content},
    ]
    result, usage = client.complete_json(messages, model=model, max_tokens=2048, validator=validate_win)
    cache_file.write_text(
        json.dumps({"result": result, "usage": usage}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return result, {**usage, "cache_hit": False}


def _consolidate_span(
    video_id: str,
    span_start_sec: float,
    span_end_sec: float,
    observations: list[dict[str, Any]],
    procedure_name_zh: str | None,
    client: ChatCompletionClient,
    model: str,
    cache_file: Path,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if cache_file.is_file():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        return cached["result"]["phases"], {**cached.get("usage", {}), "cache_hit": True}

    proc_line = f"术式名称：「{procedure_name_zh}」。\n" if procedure_name_zh else ""
    sys_prompt = (
        "你是腹腔镜手术视频阶段汇总专家。下面提供的是同一个视频按时间顺序的局部观察结果。\n"
        f"{proc_line}"
        "请将相邻且属于同一临床手术步骤/阶段的片段合并为连贯、清晰的手术阶段列表。\n"
        "核心要求：\n"
        "1. 必须合并同一持续操作的碎片窗口（例如连续几分钟都在游离胆囊床，应合并为一段），"
        "但**独立的重要过渡事件**（如暴露并离断胆囊动脉、裸化并夹闭胆囊管、装入取物袋、成段清理止血、取出标本等）必须单独保留阶段边界，不可吞并。\n"
        "2. 合并后的 description_zh 必须完整保留各片段观察到的核心解剖目标、全部关键器械、操作动作、施夹位置/数量以及是否离断，不要丢失细节，也不要编造未观察到的动作。\n"
        f"3. phases 必须按时间升序连续无空洞覆盖 [{span_start_sec:.2f}, {span_end_sec:.2f}]。\n"
        "只输出一个合法 JSON 对象：\n"
        '{"phases": [{"start_sec": 0.0, "end_sec": 180.0, "phase_name_zh": "...", "description_zh": "..."}]}'
    )
    user_payload = json.dumps(
        {
            "video_id": video_id,
            "span_sec": [round(span_start_sec, 3), round(span_end_sec, 3)],
            "observations": observations,
        },
        ensure_ascii=False,
    )

    def validate_consolidated(parsed: dict[str, Any]) -> dict[str, Any]:
        phases = parsed.get("phases")
        if not isinstance(phases, list) or not phases:
            raise ValueError("Missing non-empty 'phases' list")
        prev_end = span_start_sec - 2.0
        for idx, ph in enumerate(phases):
            s = float(ph["start_sec"])
            e = float(ph["end_sec"])
            if not (span_start_sec - 2.0 <= s < e <= span_end_sec + 2.0):
                raise ValueError(f"Phase {idx} time [{s}, {e}] invalid for [{span_start_sec}, {span_end_sec}]")
            if s < prev_end - 1e-3:
                raise ValueError(f"Phase {idx} overlaps previous end {prev_end}")
            prev_end = e
            if not str(ph.get("phase_name_zh", "")).strip() or not str(ph.get("description_zh", "")).strip():
                raise ValueError(f"Phase {idx} missing phase_name_zh or description_zh")
        return parsed

    messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_payload},
    ]
    result, usage = client.complete_json(messages, model=model, max_tokens=4096, validator=validate_consolidated)

    cleaned_phases: list[dict[str, Any]] = []
    for ph in result["phases"]:
        s = max(round(span_start_sec, 3), round(float(ph["start_sec"]), 3))
        e = min(round(span_end_sec, 3), round(float(ph["end_sec"]), 3))
        if cleaned_phases and s < cleaned_phases[-1]["end_sec"]:
            s = cleaned_phases[-1]["end_sec"]
        if s < e:
            cleaned_phases.append({
                "video_id": video_id,
                "start_sec": s,
                "end_sec": e,
                "phase_name_zh": str(ph["phase_name_zh"]).strip(),
                "description_zh": str(ph["description_zh"]).strip(),
            })
    result["phases"] = cleaned_phases
    cache_file.write_text(
        json.dumps({"result": result, "usage": usage}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return cleaned_phases, {**usage, "cache_hit": False}


def _consolidate_video(
    video_id: str,
    video_duration_sec: float,
    window_observations: list[dict[str, Any]],
    procedure_name_zh: str | None,
    client: ChatCompletionClient,
    model: str,
    cache_dir: Path,
    grid_name: str = "4x4",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run Stage-2 (or hierarchical 2-level when >40 windows) consolidation into contiguous video phases."""
    cache_file = cache_dir / f"{video_id}_CONSOLIDATED_{grid_name}.json"
    if cache_file.is_file():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        return cached["result"]["phases"], {**cached.get("usage", {}), "cache_hit": True}

    if len(window_observations) <= 40:
        return _consolidate_span(
            video_id, 0.0, video_duration_sec, window_observations, procedure_name_zh, client, model, cache_file
        )

    # Hierarchical consolidation for very long videos (e.g. CholecT50 30-65 min videos)
    mid_obs: list[dict[str, Any]] = []
    agg_prompt = 0
    agg_comp = 0
    batch_size = 25
    for b_idx, start_i in enumerate(range(0, len(window_observations), batch_size)):
        chunk = window_observations[start_i : start_i + batch_size]
        sp_s = float(chunk[0]["window_span_sec"][0])
        sp_e = float(chunk[-1]["window_span_sec"][1])
        mid_cache = cache_dir / f"{video_id}_MID_{b_idx:02d}_{grid_name}.json"
        mid_phases, u = _consolidate_span(
            video_id, sp_s, sp_e, chunk, procedure_name_zh, client, model, mid_cache
        )
        if not u.get("cache_hit"):
            agg_prompt += int(u.get("prompt_tokens", 0))
            agg_comp += int(u.get("completion_tokens", 0))
        mid_obs.extend(mid_phases)

    final_phases, u_fin = _consolidate_span(
        video_id, 0.0, video_duration_sec, mid_obs, procedure_name_zh, client, model, cache_file
    )
    if not u_fin.get("cache_hit"):
        agg_prompt += int(u_fin.get("prompt_tokens", 0))
        agg_comp += int(u_fin.get("completion_tokens", 0))
    return final_phases, {
        "prompt_tokens": agg_prompt,
        "completion_tokens": agg_comp,
        "cache_hit": bool(u_fin.get("cache_hit") and agg_prompt == 0),
    }


def run_baseline(
    case_id: str,
    target_videos: list[str],
    model: str,
    output_dir: Path,
    gt_root: Path = DEFAULT_GT_ROOT,
    base_url: str | None = None,
    window_sec: float = 32.0,
    sample_stride: int | None = None,
    concurrency: int = 4,
    provide_procedure_name: bool = True,
    allow_vid001: bool = False,
    grid: str = "4x4",
    emit_actions: bool | None = None,
    split_name: str | None = None,
) -> Path:
    """Run baseline inference on sanitized frames and output pred_case.json."""
    if grid not in GRID_LAYOUTS:
        raise ValueError(f"Unknown grid {grid!r}; choose from {', '.join(GRID_LAYOUTS)}")
    layout = GRID_LAYOUTS[grid]

    t0 = time.monotonic()
    case_dir = gt_root / case_id
    case_meta = load_sanitized_case_metadata(case_dir)
    benchmark_mode = case_meta["benchmark_mode"]
    sampling_hz = int(case_meta["sampling_hz"])

    if benchmark_mode != "cholect50" and "VID001" in target_videos and not allow_vid001:
        raise ValueError("VID001 is reserved as context by default; pass --allow-vid001 to force.")

    eff_stride = sample_stride if sample_stride is not None else (1 if sampling_hz <= 1 else 2)
    eff_emit_actions = emit_actions if emit_actions is not None else (benchmark_mode == "cholect50")

    log_banner(
        f"Baseline 推理启动 | mode={benchmark_mode} | case={case_id} | 视频={','.join(target_videos)} | "
        f"模型={model} | 拼图={grid} | emit_actions={eff_emit_actions} | 并发={max(1, concurrency)}"
    )
    procedure_name_zh, frames_by_vid = load_sanitized_case_inputs(
        case_dir, target_videos, provide_procedure_name=provide_procedure_name
    )
    total_loaded_frames = sum(len(v) for v in frames_by_vid.values())
    log_step(
        1, 3, f"加载脱敏 {sampling_hz} Hz 抽帧清单",
        f"共 {total_loaded_frames} 帧 | 步长 stride={eff_stride} | 术式先验={procedure_name_zh or '未传入'}",
    )

    client = ChatCompletionClient(base_url=base_url, attempts=4, read_timeout=300.0)
    cache_dir = output_dir / "window_cache"
    all_phases: list[dict[str, Any]] = []
    all_actions: list[dict[str, Any]] = []
    total_prompt = 0
    total_completion = 0

    for vid in target_videos:
        vid_frames = frames_by_vid[vid]
        frame_step = 1.0 / max(1, sampling_hz)
        vid_dur = float(vid_frames[-1]["local_sec"]) + frame_step
        n_windows = math.ceil(vid_dur / window_sec)
        win_jobs = []
        for w_idx in range(n_windows):
            w_start = w_idx * window_sec
            w_end = min(vid_dur, (w_idx + 1) * window_sec)
            in_win = [
                f for f in vid_frames
                if w_start - 1e-6 <= float(f["local_sec"]) < w_end - 1e-6
            ]
            sampled = in_win[::max(1, eff_stride)]
            if not sampled and in_win:
                sampled = [in_win[0]]
            win_jobs.append((w_idx, w_start, w_end, sampled))

        log_step(
            2, 3, f"{vid} 滑动窗口视觉观察",
            f"共 {len(win_jobs)} 个 {window_sec:.0f}s 窗口 (模型={model}, 并发={max(1, concurrency)})",
        )

        def _run_win(job: tuple[int, float, float, list[dict[str, Any]]]) -> tuple[int, dict[str, Any], dict[str, Any], float]:
            t_req = time.monotonic()
            res, u = _observe_window(
                case_dir, vid, job[0], job[1], job[2], job[3],
                procedure_name_zh, client, model, cache_dir,
                grid_name=grid,
                frames_per_sheet=layout["frames_per_sheet"],
                columns=layout["columns"],
                tile_width=layout["tile_width"],
                tile_height=layout["tile_height"],
                emit_actions=eff_emit_actions,
                skip_black_frames=(benchmark_mode == "cholect50"),
            )
            return job[0], res, u, time.monotonic() - t_req

        win_results: list[tuple[dict[str, Any], dict[str, Any]] | None] = [None] * len(win_jobs)
        with ProgressBar(total=len(win_jobs), desc=f"  {vid} 滑窗观察", unit="窗") as bar:
            bar.set_status(f"并发发送 {len(win_jobs)} 个视觉窗口...")
            with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
                futures = [pool.submit(_run_win, job) for job in win_jobs]
                for fut in as_completed(futures):
                    w_idx, res, u, dt = fut.result()
                    win_results[w_idx] = (res, u)
                    _, ws, we, _ = win_jobs[w_idx]
                    tag = "CACHE" if u.get("cache_hit") else f"API {dt:.2f}s"
                    bar.update(1, status=f"win#{w_idx:02d} [{ws:.0f}-{we:.0f}s] ({tag})")

        observations = []
        for (w_idx, w_start, w_end, _), win_item in zip(win_jobs, win_results):
            assert win_item is not None
            res, u = win_item
            if not u.get("cache_hit"):
                total_prompt += int(u.get("prompt_tokens", 0))
                total_completion += int(u.get("completion_tokens", 0))
            observations.append({
                "window_idx": w_idx,
                "window_span_sec": [round(w_start, 2), round(w_end, 2)],
                "window_summary_zh": res.get("window_summary_zh", ""),
                "sub_segments": res.get("sub_segments", []),
            })
            if eff_emit_actions:
                for act in res.get("actions", []):
                    as_s = max(0.0, min(vid_dur, round(float(act["start_sec"]), 3)))
                    as_e = max(0.0, min(vid_dur, round(float(act["end_sec"]), 3)))
                    if as_s < as_e:
                        all_actions.append({
                            "video_id": vid,
                            "start_sec": as_s,
                            "end_sec": as_e,
                            "instrument": str(act["instrument"]).strip(),
                            "verb": str(act["verb"]).strip(),
                            "target": str(act["target"]).strip(),
                        })

        log_step(3, 3, f"{vid} 视频级阶段归并", f"汇总 {len(observations)} 条窗口观察...")
        with ProgressBar(total=1, desc=f"  {vid} 阶段归并", unit="次") as bar:
            bar.set_status("正在请求大模型归并全片阶段...")
            t_con = time.monotonic()
            consolidated, c_usage = _consolidate_video(
                vid, vid_dur, observations, procedure_name_zh, client, model, cache_dir,
                grid_name=grid,
            )
            dt_con = time.monotonic() - t_con
            tag = "CACHE" if c_usage.get("cache_hit") else f"API {dt_con:.2f}s"
            bar.update(1, status=f"归并出 {len(consolidated)} 段 ({tag})")
        if not c_usage.get("cache_hit"):
            total_prompt += int(c_usage.get("prompt_tokens", 0))
            total_completion += int(c_usage.get("completion_tokens", 0))
        all_phases.extend(consolidated)

    wall_time = round(time.monotonic() - t0, 2)
    pred_obj: dict[str, Any] = {
        "schema_version": "1.1.0" if benchmark_mode == "cholect50" else "1.0.0",
        "benchmark_mode": benchmark_mode,
        "case_id": case_id,
        "model_name": model,
        "target_videos": target_videos,
        "phases": all_phases,
        "key_events": [],
        "run_metadata": {
            "input_mode": f"frames_{sampling_hz}hz_stride{eff_stride}_grid{grid}",
            "grid": grid,
            "frames_per_sheet": layout["frames_per_sheet"],
            "grid_columns": layout["columns"],
            "tile_width": layout["tile_width"],
            "tile_height": layout["tile_height"],
            "provide_procedure_name": provide_procedure_name,
            "emit_actions": eff_emit_actions,
            "prompt_tokens": total_prompt,
            "completion_tokens": total_completion,
            "wall_time_sec": wall_time,
        },
    }
    if split_name is not None:
        pred_obj["run_metadata"]["evaluation_split"] = split_name
    if eff_emit_actions:
        pred_obj["actions"] = all_actions

    output_dir.mkdir(parents=True, exist_ok=True)
    pred_path = output_dir / "pred_case.json"
    pred_path.write_text(json.dumps(pred_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    act_note = f", {len(all_actions)} actions" if eff_emit_actions else ""
    print(
        f"[{case_id}] Baseline complete: {len(all_phases)} phases{act_note} in {wall_time}s "
        f"(tokens: in={total_prompt}, out={total_completion}) -> {pred_path}"
    )
    return pred_path


def _resolve_baseline_videos(
    case_dir: Path,
    videos_arg: str | None,
    split_arg: str | None,
    cholect50_spec_path: Path = DEFAULT_CHOLECT50_SPEC_PATH,
) -> tuple[list[str], str | None]:
    """Resolve target_videos for baseline without reading any GT annotation files."""
    if videos_arg and split_arg:
        raise ValueError("Cannot specify both --videos and --split; choose one.")
    if videos_arg:
        vids = [v.strip().upper() for v in videos_arg.split(",") if v.strip()]
        if not vids:
            raise ValueError("--videos did not contain any valid video IDs")
        return vids, None
    if split_arg:
        meta = load_sanitized_case_metadata(case_dir)
        if meta["benchmark_mode"] == "cholect50":
            spec = load_cholect50_spec(cholect50_spec_path)
            all_ids = list((spec.get("splits") or {}).get("all") or [])
            if not all_ids:
                raise ValueError(f"CholecT50 spec at {cholect50_spec_path} is missing splits.all")
            canonical, vids = resolve_cholect50_split(split_arg, all_ids, spec)
            return vids, canonical
        key = split_arg.strip().lower()
        if key not in ("all", "full"):
            raise ValueError(
                f"--split {split_arg!r} is only defined for cholect50 cases; "
                f"use --split all or --videos for {meta['benchmark_mode']} cases."
            )
        manifest_path: Path = meta["manifest_path"]
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Missing frames manifest: {manifest_path}")
        ordered_vids: list[str] = []
        seen: set[str] = set()
        with manifest_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                vid = str(json.loads(line).get("video_id", "")).strip().upper()
                if vid and vid not in seen:
                    seen.add(vid)
                    ordered_vids.append(vid)
        return ordered_vids, "all"
    return ["VID004"], None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run simple VLM baseline on sanitized benchmark frames.")
    parser.add_argument("--case", required=True, help="Case ID (e.g. case_255 or cholect50)")
    parser.add_argument("--videos", default=None, help="Comma-separated video IDs (default VID004 when --split omitted)")
    parser.add_argument(
        "--split",
        default=None,
        help="CholecT50 split selector: all|full|val|validation|test|val_test|train",
    )
    parser.add_argument("--cholect50-spec", type=Path, default=DEFAULT_CHOLECT50_SPEC_PATH)
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Default {DEFAULT_MODEL}")
    parser.add_argument("--output", required=True, type=Path, help="Output directory for pred_case.json")
    parser.add_argument("--gt-root", type=Path, default=DEFAULT_GT_ROOT)
    parser.add_argument("--base-url", help="Override OpenAI-compatible /v1 base URL")
    parser.add_argument("--window-sec", type=float, default=32.0)
    parser.add_argument("--sample-stride", type=int, default=None, help="Stride over frames (default 1 for 1Hz, 2 for 5Hz)")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument(
        "--grid",
        choices=tuple(GRID_LAYOUTS),
        default="4x4",
        help="Contact-sheet layout: 2x2 (4 frames), 4x4 (16 frames), or 8x8 (64 frames)",
    )
    parser.add_argument("--emit-actions", action="store_true", default=None, help="Emit structured 3-field actions[]")
    parser.add_argument("--no-emit-actions", dest="emit_actions", action="store_false")
    parser.add_argument("--no-procedure-name", action="store_true", help="Do not pass procedure name prior")
    parser.add_argument("--allow-vid001", action="store_true", help="Allow running on VID001")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    gt_root = args.gt_root.resolve()
    target_videos, split_name = _resolve_baseline_videos(
        gt_root / args.case,
        args.videos,
        args.split,
        cholect50_spec_path=args.cholect50_spec.resolve(),
    )
    run_baseline(
        case_id=args.case,
        target_videos=target_videos,
        model=args.model,
        output_dir=args.output.resolve(),
        gt_root=gt_root,
        base_url=args.base_url,
        window_sec=args.window_sec,
        sample_stride=args.sample_stride,
        concurrency=args.concurrency,
        provide_procedure_name=not args.no_procedure_name,
        allow_vid001=args.allow_vid001,
        grid=args.grid,
        emit_actions=args.emit_actions,
        split_name=split_name,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
