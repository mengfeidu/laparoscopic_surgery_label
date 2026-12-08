#!/usr/bin/env python3
"""Independent QC validator for formatted surgical benchmark GT data."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import subprocess
import sys

from PIL import Image

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from build_rubric import (
    DEFAULT_RUBRIC_ROOT,
    DEFAULT_TAXONOMY_PATH,
    load_taxonomy,
    validate_rubric_against_case,
)
from cli_progress import ProgressBar, log_banner, log_step
from format_gt import (
    DEFAULT_OUT_ROOT,
    DEFAULT_RAW_ROOT,
    discover_case_inputs,
    find_binary,
    parse_xlsx_case,
    sample_5hz_frames,
    sha256_file,
)


def _check_image_header(task: tuple[str, int, int]) -> str | None:
    """Verify a JPEG file opens cleanly and matches expected (width, height)."""
    img_path, exp_w, exp_h = task
    try:
        with Image.open(img_path) as img:
            if img.size != (exp_w, exp_h):
                return f"{img_path}: size {img.size} != expected {(exp_w, exp_h)}"
            img.verify()
    except Exception as exc:
        return f"{img_path}: corrupt image ({exc})"
    return None


def _check_video_frames_and_sha(task: tuple[str, str, str | None, str, str]) -> dict[str, object]:
    """Verify copied video SHA256 and cross-check ffprobe decoded frame PTS against timeline.json."""
    vid_id, dst_mp4_str, raw_mp4_str, timeline_str, ffprobe_bin = task
    dst_mp4 = Path(dst_mp4_str)
    timeline = json.loads(Path(timeline_str).read_text(encoding="utf-8"))
    dst_sha = sha256_file(dst_mp4)
    raw_sha = sha256_file(Path(raw_mp4_str)) if raw_mp4_str else None

    proc = subprocess.run(
        [
            ffprobe_bin, "-threads", "8", "-v", "error", "-select_streams", "v:0",
            "-show_frames", "-show_entries", "frame=best_effort_timestamp_time,pts_time",
            "-of", "json", str(dst_mp4),
        ],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe frame check failed on {dst_mp4}: {proc.stderr.strip()}")
    frames = json.loads(proc.stdout).get("frames", [])
    if not frames:
        raise RuntimeError(f"No decoded frames in {dst_mp4}")
    frm_pts = [float(f.get("best_effort_timestamp_time", f.get("pts_time"))) for f in frames]
    origin = frm_pts[0]
    frm_times = [t - origin for t in frm_pts]
    tl_times = timeline["times"]
    max_pts_diff = (
        max(abs(a - b) for a, b in zip(frm_times, tl_times))
        if len(frm_times) == len(tl_times)
        else float("inf")
    )
    return {
        "video_id": vid_id,
        "dst_sha256": dst_sha,
        "raw_sha256": raw_sha,
        "decoded_frame_count": len(frm_times),
        "timeline_count": len(tl_times),
        "max_pts_diff": max_pts_diff,
    }


def _validate_frames_only_case(
    case_id: str,
    case_out: Path,
    gt_case: dict[str, Any],
    gt_case_path: Path,
    dataset_index: dict[str, Any],
    workers: int,
) -> dict[str, object]:
    """QC validation branch for pre-extracted frame datasets such as CholecT50 (media_type=frames_only)."""
    errors: list[str] = []
    videos = gt_case["videos"]
    phases = gt_case["phases"]
    manifest_name = str(gt_case.get("frames_manifest_file", "gt_frames_1hz.jsonl"))
    jsonl_path = case_out / manifest_name
    if not jsonl_path.is_file():
        raise FileNotFoundError(f"Missing frames manifest: {jsonl_path}")

    index_entry = next((c for c in dataset_index.get("cases", []) if c.get("case_id") == case_id), None)
    if index_entry is None:
        errors.append(f"Check 2 failed: {case_id} missing from dataset_index.json")
    elif index_entry.get("gt_case_sha256") != sha256_file(gt_case_path):
        errors.append("Check 2 failed: dataset_index.json gt_case_sha256 mismatch")

    taxonomy = load_taxonomy(DEFAULT_TAXONOMY_PATH)
    proc_code = str(gt_case.get("procedure_code", "cholect50_cholecystectomy"))
    valid_codes = {p["code"] for p in taxonomy["procedures"][proc_code]["phases"]}

    log_step(1, 3, "检查视频元信息与阶段连续性", f"{len(videos)} 视频, {len(phases)} 阶段")
    phases_by_vid: dict[str, list[dict[str, Any]]] = {v["video_id"]: [] for v in videos}
    for ph in phases:
        if ph.get("standard_phase_code") not in valid_codes:
            errors.append(f"Invalid standard_phase_code in {ph.get('phase_id')}: {ph.get('standard_phase_code')}")
        phases_by_vid[ph["video_id"]].append(ph)

    vid_meta_by_id = {v["video_id"]: v for v in videos}
    for v in videos:
        vid = v["video_id"]
        v_phases = phases_by_vid[vid]
        if not v_phases:
            errors.append(f"No phases for {vid}")
            continue
        if abs(float(v_phases[0]["local_time"]["start_sec"]) - 0.0) > 1e-6:
            errors.append(f"{vid}: first phase does not start at 0.0s")
        for idx, ph in enumerate(v_phases):
            s = float(ph["local_time"]["start_sec"])
            e = float(ph["local_time"]["end_sec"])
            if not (s < e):
                errors.append(f"{ph['phase_id']}: invalid range [{s}, {e}]")
            if idx > 0:
                prev_e = float(v_phases[idx - 1]["local_time"]["end_sec"])
                if abs(prev_e - s) > 1e-6:
                    errors.append(f"{vid}: gap/overlap before {ph['phase_id']}")
        if abs(float(v_phases[-1]["local_time"]["end_sec"]) - float(v["duration_sec"])) > 1e-6:
            errors.append(f"{vid}: last phase end != duration_sec")

    log_step(2, 3, "校验 1 Hz 逐帧清单与三元组字段")
    rows = [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    expected_total = sum(int(v["sampled_frame_count"]) for v in videos)
    if len(rows) != expected_total:
        errors.append(f"Manifest row count {len(rows)} != expected {expected_total}")

    img_tasks: list[tuple[str, int, int]] = []
    for gi, row in enumerate(rows):
        vid = row["video_id"]
        meta = vid_meta_by_id[vid]
        if int(row["global_sample_idx"]) != gi:
            errors.append(f"global_sample_idx mismatch at row {gi}")
            break
        img_p = case_out / row["image_path"]
        if not img_p.is_file():
            errors.append(f"Missing frame image: {img_p}")
            break
        if row.get("standard_phase_code") not in valid_codes:
            errors.append(f"Invalid phase code in manifest at {vid} #{row['sample_idx']}")
            break
        rw, rh = int(row["width"]), int(row["height"])
        allowed_res = meta.get("resolutions")
        if allowed_res and [rw, rh] not in allowed_res:
            errors.append(f"Unexpected resolution {[rw, rh]} in manifest at {vid} #{row['sample_idx']}")
            break
        img_tasks.append((str(img_p), rw, rh))

    log_step(3, 3, "校验抽帧图片尺寸与可读性", f"共 {len(img_tasks)} 张图片")
    img_errs: list[str] = []
    batch_size = 1000
    batches = [img_tasks[i : i + batch_size] for i in range(0, len(img_tasks), batch_size)]

    def _chk_batch(batch: list[tuple[str, int, int]]) -> list[str]:
        return [res for res in (_check_image_header(t) for t in batch) if res is not None]

    with ProgressBar(total=len(img_tasks), desc=f"  {case_id} 图片校验", unit="张") as bar:
        if batches:
            with ThreadPoolExecutor(max_workers=max(4, min(32, workers * 4))) as pool:
                fut_map = {pool.submit(_chk_batch, b): len(b) for b in batches}
                for fut in as_completed(fut_map):
                    img_errs.extend(fut.result())
                    bar.update(fut_map[fut])
    if img_errs:
        errors.extend(img_errs[:10])

    return {
        "case_id": case_id,
        "media_type": "frames_only",
        "status": "PASS" if not errors else "FAIL",
        "checks": {
            "video_count": len(videos),
            "phase_count": len(phases),
            "validated_frames": len(img_tasks),
        },
        "errors": errors,
    }


def validate_case(
    case_id: str,
    out_root: Path,
    raw_root: Path,
    workers: int,
) -> dict[str, object]:
    """Run QC checks on gt_formatted/<case_id>/ (supports clinical video+5Hz and frames_only modes)."""
    log_banner(f"GT 质控校验启动 | case={case_id}")
    case_out = out_root / case_id
    gt_case_path = case_out / "gt_case.json"
    index_path = out_root / "dataset_index.json"
    if not gt_case_path.is_file():
        raise FileNotFoundError(f"Missing required formatted file: {gt_case_path}")
    if not index_path.is_file():
        raise FileNotFoundError(f"Missing required formatted file: {index_path}")

    gt_case = json.loads(gt_case_path.read_text(encoding="utf-8"))
    dataset_index = json.loads(index_path.read_text(encoding="utf-8"))

    if gt_case.get("media_type") == "frames_only":
        return _validate_frames_only_case(case_id, case_out, gt_case, gt_case_path, dataset_index, workers)

    ffprobe_bin = find_binary("ffprobe")
    jsonl_path = case_out / "gt_frames_5hz.jsonl"
    csv_path = case_out / "gt_summary.csv"

    for required in (jsonl_path, csv_path):
        if not required.is_file():
            raise FileNotFoundError(f"Missing required formatted file: {required}")
    videos = gt_case["videos"]
    phases = gt_case["phases"]
    key_events = gt_case["key_events"]

    errors: list[str] = []

    log_step(1, 4, "检查视频文件与 Excel 分块结构", f"{len(videos)} 段视频")
    # Check 1: Video & Excel block count match
    formatted_mp4s = sorted((case_out / "videos").glob("*.mp4"))
    if len(formatted_mp4s) != len(videos):
        errors.append(
            f"Check 1 failed: videos/ has {len(formatted_mp4s)} mp4s vs gt_case has {len(videos)}"
        )
    expected_video_names = [Path(v["video_file"]).name for v in videos]
    if [p.name for p in formatted_mp4s] != expected_video_names:
        errors.append("Check 1 failed: videos/ filenames do not match gt_case.json videos[]")

    raw_case_dir = raw_root / case_id
    raw_mp4_map: dict[str, str] = {}
    if raw_case_dir.is_dir():
        raw_xlsx, raw_mp4s = discover_case_inputs(raw_case_dir)
        raw_mp4_map = {p.name: str(p) for p in raw_mp4s}
        if [p.name for p in raw_mp4s] != expected_video_names:
            errors.append("Check 1 failed: raw video filenames differ from formatted video filenames")
        if sha256_file(raw_xlsx) != gt_case["raw_excel_sha256"]:
            errors.append("Check 2 failed: raw_excel_sha256 mismatch")
        parsed_excel = parse_xlsx_case(raw_xlsx, expected_video_names)
        if len(parsed_excel["phases_by_video"]) != len(videos):
            errors.append("Check 1 failed: Excel block count != video count")

    # Check 2 & Check 6 (parallel SHA256 + ffprobe packet PTS cross-check)
    pkt_tasks = []
    for v in videos:
        mp4_path = case_out / v["video_file"]
        tl_path = case_out / v["timeline_file"]
        if not mp4_path.is_file():
            errors.append(f"Missing copied video: {mp4_path}")
            continue
        if not tl_path.is_file():
            errors.append(f"Missing timeline file: {tl_path}")
            continue
        pkt_tasks.append((
            v["video_id"],
            str(mp4_path),
            raw_mp4_map.get(mp4_path.name),
            str(tl_path),
            ffprobe_bin,
        ))

    log_step(2, 4, "校验视频 SHA256 与 ffprobe 逐帧 PTS", f"{len(pkt_tasks)} 段视频")
    vid_checks_ordered: list[dict[str, object] | None] = [None] * len(pkt_tasks)
    with ProgressBar(total=len(pkt_tasks), desc=f"  {case_id} 视频时间轴校验", unit="视频") as bar:
        if pkt_tasks:
            with ProcessPoolExecutor(max_workers=max(1, min(workers, len(pkt_tasks)))) as pool:
                future_to_idx = {
                    pool.submit(_check_video_frames_and_sha, task): i
                    for i, task in enumerate(pkt_tasks)
                }
                for fut in as_completed(future_to_idx):
                    idx = future_to_idx[fut]
                    res = fut.result()
                    vid_checks_ordered[idx] = res
                    bar.update(1, status=f"{res['video_id']} ({res['decoded_frame_count']} 帧)")
    vid_checks = [vc for vc in vid_checks_ordered if vc is not None]

    vid_meta_by_id = {v["video_id"]: v for v in videos}
    for vc in vid_checks:
        v_id = str(vc["video_id"])
        meta = vid_meta_by_id[v_id]
        if vc["dst_sha256"] != meta["sha256"]:
            errors.append(f"Check 2 failed ({v_id}): copied SHA256 != gt_case.json sha256")
        if vc["raw_sha256"] is not None and vc["raw_sha256"] != vc["dst_sha256"]:
            errors.append(f"Check 2 failed ({v_id}): copied SHA256 != raw SHA256")
        if vc["decoded_frame_count"] != meta["source_frame_count"] or vc["timeline_count"] != meta["source_frame_count"]:
            errors.append(
                f"Check 6 failed ({v_id}): decoded_frame_count={vc['decoded_frame_count']}, "
                f"timeline={vc['timeline_count']}, source_frame_count={meta['source_frame_count']}"
            )
        if float(vc["max_pts_diff"]) > 1e-5:
            errors.append(f"Check 6 failed ({v_id}): max PTS diff {vc['max_pts_diff']} > 1e-5")

    index_entry = next((c for c in dataset_index.get("cases", []) if c["case_id"] == case_id), None)
    if index_entry is None:
        errors.append(f"Check 2 failed: {case_id} missing from dataset_index.json")
    elif index_entry.get("gt_case_sha256") != sha256_file(gt_case_path):
        errors.append("Check 2 failed: dataset_index.json gt_case_sha256 mismatch")

    # Check 6 (timeline strict monotonicity) + Check 3 & 4 (continuity & upper bounds)
    phases_by_vid: dict[str, list[dict[str, object]]] = {v["video_id"]: [] for v in videos}
    for ph in phases:
        phases_by_vid[ph["video_id"]].append(ph)

    events_by_vid: dict[str, list[dict[str, object]]] = {v["video_id"]: [] for v in videos}
    for ev in key_events:
        events_by_vid[ev["video_id"]].append(ev)

    expected_5hz_by_vid: dict[str, list[int]] = {}
    timelines_by_vid: dict[str, dict[str, object]] = {}

    for v in videos:
        v_id = v["video_id"]
        tl = json.loads((case_out / v["timeline_file"]).read_text(encoding="utf-8"))
        timelines_by_vid[v_id] = tl
        times = tl["times"]
        if abs(times[0] - 0.0) > 1e-9:
            errors.append(f"Check 6 failed ({v_id}): timeline times[0]={times[0]} != 0.0")
        if any(b <= a for a, b in zip(times, times[1:])):
            errors.append(f"Check 6 failed ({v_id}): non-monotonic timeline PTS")
        sampled = sample_5hz_frames(times, float(tl["duration_seconds"]))
        expected_5hz_by_vid[v_id] = sampled
        if len(sampled) != v["sampled_5hz_count"]:
            errors.append(
                f"Check 5 failed ({v_id}): sampled_5hz_count={v['sampled_5hz_count']} != {len(sampled)}"
            )

        v_phases = phases_by_vid[v_id]
        if not v_phases:
            errors.append(f"Check 3 failed ({v_id}): no phases present")
            continue
        if abs(float(v_phases[0]["local_time"]["start_sec"]) - 0.0) > 1e-6:
            errors.append(f"Check 3 failed ({v_id}): first phase does not start at 0.0s")
        for idx, ph in enumerate(v_phases):
            s_sec = float(ph["local_time"]["start_sec"])
            e_sec = float(ph["local_time"]["end_sec"])
            s_frm = int(ph["source_frames"]["start_frame"])
            e_frm = int(ph["source_frames"]["end_frame"])
            s_5 = int(ph["frames_5hz"]["start_idx"])
            e_5 = int(ph["frames_5hz"]["end_idx"])
            if not (s_sec < e_sec and s_frm < e_frm and s_5 <= e_5):
                errors.append(f"Check 3 failed ({ph['phase_id']}): invalid range")
            if int(ph["frames_5hz"]["count"]) != e_5 - s_5:
                errors.append(f"Check 3 failed ({ph['phase_id']}): frames_5hz.count mismatch")
            if idx > 0:
                prev = v_phases[idx - 1]
                if abs(float(prev["local_time"]["end_sec"]) - s_sec) > 1e-6:
                    errors.append(f"Check 3 failed ({v_id}): time gap/overlap before {ph['phase_id']}")
                if int(prev["source_frames"]["end_frame"]) != s_frm:
                    errors.append(f"Check 3 failed ({v_id}): source_frame gap/overlap before {ph['phase_id']}")
                if int(prev["frames_5hz"]["end_idx"]) != s_5:
                    errors.append(f"Check 3 failed ({v_id}): frames_5hz gap/overlap before {ph['phase_id']}")

        last_ph = v_phases[-1]
        if float(last_ph["local_time"]["end_sec"]) > float(v["duration_sec"]) + 1e-6:
            errors.append(f"Check 4 failed ({v_id}): annotated_end_sec > duration_sec")
        tail = v.get("unannotated_tail")
        if tail is not None:
            if int(tail["start_source_frame"]) != int(last_ph["source_frames"]["end_frame"]):
                errors.append(f"Check 3 failed ({v_id}): unannotated_tail start_source_frame mismatch")
            if int(tail["end_source_frame"]) != int(v["source_frame_count"]):
                errors.append(f"Check 3 failed ({v_id}): unannotated_tail end_source_frame mismatch")
            if int(tail["start_5hz_idx"]) != int(last_ph["frames_5hz"]["end_idx"]):
                errors.append(f"Check 3 failed ({v_id}): unannotated_tail start_5hz_idx mismatch")
            if int(tail["end_5hz_idx"]) != int(v["sampled_5hz_count"]):
                errors.append(f"Check 3 failed ({v_id}): unannotated_tail end_5hz_idx mismatch")

        for ev in events_by_vid[v_id]:
            ev_sec = float(ev["local_time"]["sec"])
            if not (0.0 <= ev_sec <= float(v["duration_sec"]) + 1e-6):
                errors.append(f"Check 4 failed ({ev['event_id']}): key_event out of video duration")

    # Check 5: 5 Hz images, dimensions, JSONL manifest, and label alignment
    jsonl_rows = [
        json.loads(line)
        for line in jsonl_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    total_expected_5hz = sum(int(v["sampled_5hz_count"]) for v in videos)
    if len(jsonl_rows) != total_expected_5hz:
        errors.append(
            f"Check 5 failed: gt_frames_5hz.jsonl has {len(jsonl_rows)} rows != {total_expected_5hz}"
        )

    actual_jpgs = sorted(
        str(p.relative_to(case_out)) for p in (case_out / "frames_5hz").rglob("*.jpg")
    )
    manifest_jpgs = [row["image_path"] for row in jsonl_rows]
    if sorted(manifest_jpgs) != actual_jpgs:
        errors.append(
            f"Check 5 failed: frames_5hz/*.jpg ({len(actual_jpgs)}) != manifest ({len(manifest_jpgs)})"
        )

    img_tasks: list[tuple[str, int, int]] = []
    for global_i, row in enumerate(jsonl_rows):
        v_id = row["video_id"]
        meta = vid_meta_by_id[v_id]
        s_idx = int(row["sample_idx"])
        if int(row["global_sample_idx"]) != global_i:
            errors.append(f"Check 5 failed: global_sample_idx mismatch at row {global_i}")
            break
        if row["width"] != meta["width"] or row["height"] != meta["height"]:
            errors.append(f"Check 5 failed: manifest dimensions mismatch at {row['image_path']}")
            break
        if row["source_frame"] != expected_5hz_by_vid[v_id][s_idx]:
            errors.append(f"Check 5 failed: source_frame mismatch at {row['image_path']}")
            break
        matched_phase = next(
            (
                ph for ph in phases_by_vid[v_id]
                if int(ph["frames_5hz"]["start_idx"]) <= s_idx < int(ph["frames_5hz"]["end_idx"])
            ),
            None,
        )
        if matched_phase is None:
            if row["is_annotated"] or row["phase_id"] is not None:
                errors.append(f"Check 5 failed: tail frame marked annotated at {row['image_path']}")
                break
        else:
            if (
                not row["is_annotated"]
                or row["phase_id"] != matched_phase["phase_id"]
                or row["phase_name_zh"] != matched_phase["phase_name_zh"]
            ):
                errors.append(f"Check 5 failed: phase mismatch at {row['image_path']}")
                break
        img_tasks.append((str(case_out / row["image_path"]), int(meta["width"]), int(meta["height"])))

    log_step(3, 4, "校验 5 Hz 抽帧图片与清单一致性", f"共 {len(img_tasks)} 张图片")
    img_errs: list[str] = []
    batch_size = 500
    batches = [img_tasks[i:i + batch_size] for i in range(0, len(img_tasks), batch_size)]

    def _check_batch(batch: list[tuple[str, int, int]]) -> list[str]:
        errs: list[str] = []
        for t in batch:
            r = _check_image_header(t)
            if r is not None:
                errs.append(r)
        return errs

    with ProgressBar(total=len(img_tasks), desc=f"  {case_id} 抽帧图片校验", unit="张") as bar:
        if batches:
            with ThreadPoolExecutor(max_workers=max(4, min(32, workers * 4))) as pool:
                future_to_cnt = {pool.submit(_check_batch, b): len(b) for b in batches}
                for fut in as_completed(future_to_cnt):
                    img_errs.extend(fut.result())
                    bar.update(future_to_cnt[fut])
    if img_errs:
        errors.extend(img_errs[:10])
        if len(img_errs) > 10:
            errors.append(f"... and {len(img_errs) - 10} more image header errors")

    # Check 7: gt_eval_rubric.json completeness & consistency
    log_step(4, 4, "校验锁定评分细则 (Rubric) 一致性")
    rubric_path = case_out / "gt_eval_rubric.json"
    rubric_phases_count = 0
    rubric_items_count = 0
    if not rubric_path.is_file():
        errors.append(f"Check 7 failed: missing {rubric_path}")
    else:
        rubric_data = json.loads(rubric_path.read_text(encoding="utf-8"))
        taxonomy = load_taxonomy(DEFAULT_TAXONOMY_PATH)
        r_errors, rubric_items_count = validate_rubric_against_case(
            rubric_data, gt_case, taxonomy, require_locked=True
        )
        errors.extend(f"Check 7 failed: {e}" for e in r_errors)
        rubric_phases_count = len(rubric_data.get("phases", []))

        src_rubric_path = DEFAULT_RUBRIC_ROOT / f"{case_id}.rubric.json"
        dst_rubric_sha = sha256_file(rubric_path)
        if src_rubric_path.is_file() and sha256_file(src_rubric_path) != dst_rubric_sha:
            errors.append(
                "Check 7 failed: gt_eval_rubric.json differs from benchmark/rubrics source"
            )
        if index_entry is not None and index_entry.get("gt_rubric_sha256") != dst_rubric_sha:
            errors.append("Check 7 failed: dataset_index.json gt_rubric_sha256 mismatch")

    report = {
        "case_id": case_id,
        "status": "PASS" if not errors else "FAIL",
        "checks": {
            "video_count": len(videos),
            "phase_count": len(phases),
            "key_event_count": len(key_events),
            "validated_5hz_images": len(img_tasks),
            "max_pts_diff_sec": max((float(vc["max_pts_diff"]) for vc in vid_checks), default=0.0),
            "validated_rubric_phases": rubric_phases_count,
            "validated_rubric_items": rubric_items_count,
        },
        "errors": errors,
    }
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate formatted surgical benchmark GT data.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--case", help="Case ID to validate (e.g. case_255)")
    group.add_argument("--all", action="store_true", help="Validate all cases under --out-root")
    parser.add_argument("--raw-root", type=Path, default=DEFAULT_RAW_ROOT)
    parser.add_argument("--out-root", type=Path, default=DEFAULT_OUT_ROOT)
    parser.add_argument("--workers", type=int, default=8)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    out_root = args.out_root.resolve()
    raw_root = args.raw_root.resolve()

    if args.all:
        cases = sorted(p.parent.name for p in out_root.glob("*/gt_case.json"))
        if not cases:
            raise ValueError(f"No formatted cases found in {out_root}")
    else:
        cases = [args.case]

    reports = [validate_case(c, out_root, raw_root, args.workers) for c in cases]
    print(json.dumps(reports if len(reports) > 1 else reports[0], ensure_ascii=False, indent=2))
    return 0 if all(r["status"] == "PASS" for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
