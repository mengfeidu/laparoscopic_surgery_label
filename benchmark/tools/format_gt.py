#!/usr/bin/env python3
"""Format raw human clinical expert annotations and videos into benchmark GT."""

from __future__ import annotations

import argparse
import bisect
from concurrent.futures import ProcessPoolExecutor
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile


SAMPLE_HZ = 5
SCHEMA_VERSION = "1.0.0"
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RAW_ROOT = REPO_ROOT / "benchmark" / "human_gt_raw"
DEFAULT_OUT_ROOT = REPO_ROOT / "benchmark" / "gt_formatted"

XML_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
REL_ATTR = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def find_binary(name: str) -> str:
    """Locate bundled ffmpeg/ffprobe in repo tools/bin first, then PATH."""
    bundled = REPO_ROOT / "tools" / "bin" / name
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return str(bundled)
    found = shutil.which(name)
    if found:
        return found
    raise RuntimeError(f"Missing required executable: {name}")


def sha256_file(path: Path) -> str:
    """Compute SHA256 hex digest of a file using 4 MiB chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def save_json_atomic(path: Path, data: object) -> None:
    """Write JSON atomically without NaN/Infinity."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=".pending-", delete=False
    ) as handle:
        tmp_path = Path(handle.name)
        json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp_path, 0o644)
    tmp_path.replace(path)


def save_text_atomic(path: Path, content: str, encoding: str = "utf-8") -> None:
    """Write text atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding=encoding, dir=path.parent, prefix=".pending-", delete=False
    ) as handle:
        tmp_path = Path(handle.name)
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp_path, 0o644)
    tmp_path.replace(path)


def copy_file_atomic(src: Path, dst: Path) -> None:
    """Copy a large file atomically via a temporary sibling file."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=dst.parent, prefix=f".copy-{dst.name}-", delete=False
    ) as handle:
        tmp_path = Path(handle.name)
    try:
        shutil.copy2(src, tmp_path)
        tmp_path.replace(dst)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def parse_excel_time(raw_val: str | float | int) -> float:
    """Parse Excel numeric day-fraction or HH:MM:SS string into seconds."""
    if isinstance(raw_val, (int, float)):
        sec = float(raw_val) * 86400.0
    else:
        text = str(raw_val).strip()
        if ":" in text:
            parts = text.split(":")
            if len(parts) == 3:
                h, m, s = float(parts[0]), float(parts[1]), float(parts[2])
                sec = h * 3600.0 + m * 60.0 + s
            elif len(parts) == 2:
                m, s = float(parts[0]), float(parts[1])
                sec = m * 60.0 + s
            else:
                raise ValueError(f"Unsupported time string: {text!r}")
        else:
            sec = float(text) * 86400.0
    if not math.isfinite(sec) or sec < 0:
        raise ValueError(f"Invalid timestamp value: {raw_val!r}")
    nearest_int = round(sec)
    if abs(sec - nearest_int) < 1e-3:
        return float(nearest_int)
    return round(sec, 3)


def format_hms(seconds: float) -> str:
    """Format seconds as HH:MM:SS (with .mmm only if non-integer second)."""
    total_ms = round(seconds * 1000)
    whole_s, ms = divmod(total_ms, 1000)
    h, rem = divmod(whole_s, 3600)
    m, s = divmod(rem, 60)
    if ms == 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def _read_sheet_rows(xlsx_path: Path) -> dict[str, list[tuple[int, dict[str, str]]]]:
    """Read non-empty rows of all sheets from an .xlsx archive using stdlib XML."""
    sheets_data: dict[str, list[tuple[int, dict[str, str]]]] = {}
    with zipfile.ZipFile(xlsx_path) as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot.findall("m:si", XML_NS):
                shared.append("".join(t.text or "" for t in si.findall(".//m:t", XML_NS)))

        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rels = {r.attrib["Id"]: r.attrib["Target"] for r in rels_root}

        for sheet_el in wb_root.findall(".//m:sheet", XML_NS):
            name = sheet_el.attrib.get("name", "")
            rid = sheet_el.attrib.get(REL_ATTR, "")
            target = rels[rid].lstrip("/")
            if not target.startswith("xl/"):
                target = f"xl/{target}"
            ws_root = ET.fromstring(zf.read(target))
            rows_out: list[tuple[int, dict[str, str]]] = []
            for row_el in ws_root.findall(".//m:sheetData/m:row", XML_NS):
                rnum = int(row_el.attrib.get("r", 0))
                cells: dict[str, str] = {}
                for c_el in row_el.findall("m:c", XML_NS):
                    ref = c_el.attrib.get("r", "")
                    col = "".join(ch for ch in ref if ch.isalpha())
                    ctype = c_el.attrib.get("t", "")
                    v_el = c_el.find("m:v", XML_NS)
                    is_el = c_el.find("m:is", XML_NS)
                    val: str | None = None
                    if ctype == "s" and v_el is not None and v_el.text is not None:
                        val = shared[int(v_el.text)]
                    elif ctype == "inlineStr" and is_el is not None:
                        val = "".join(t.text or "" for t in is_el.findall(".//m:t", XML_NS))
                    elif v_el is not None and v_el.text is not None:
                        val = v_el.text
                    if val is not None and val.strip() != "":
                        cells[col] = val.strip()
                if cells:
                    rows_out.append((rnum, cells))
            sheets_data[name] = rows_out
    return sheets_data


def parse_xlsx_case(xlsx_path: Path, mp4_names: list[str]) -> dict[str, object]:
    """Parse 手术阶段 and 关键事件 directly by video block structure."""
    sheets = _read_sheet_rows(xlsx_path)
    if "手术阶段" not in sheets:
        raise ValueError(f"Workbook missing '手术阶段' sheet: {xlsx_path}")

    block_re = re.compile(r"^视频\s*(\d+)\s*·\s*文件名")
    phase_blocks: dict[int, list[dict[str, object]]] = {}
    declared_filenames: dict[int, str] = {}
    cur_vid: int | None = None

    for rnum, cells in sheets["手术阶段"]:
        col_a = cells.get("A", "")
        match = block_re.match(col_a)
        if match:
            cur_vid = int(match.group(1))
            if cur_vid in phase_blocks:
                raise ValueError(f"Duplicate video block {cur_vid} in 手术阶段 row {rnum}")
            phase_blocks[cur_vid] = []
            col_b = cells.get("B", "")
            if col_b and "先到" not in col_b:
                declared_filenames[cur_vid] = col_b
            continue
        if cur_vid is None:
            continue
        if col_a.startswith("阶段名称") or col_a.startswith("跳到视频"):
            continue
        if any(col in cells for col in ("A", "B", "C", "D")):
            if "A" not in cells or "B" not in cells or "C" not in cells:
                raise ValueError(
                    f"Incomplete phase row {rnum} in 视频 {cur_vid}: {cells}"
                )
            start_sec = parse_excel_time(cells["B"])
            end_sec = parse_excel_time(cells["C"])
            if not (start_sec < end_sec):
                raise ValueError(
                    f"Phase row {rnum} in 视频 {cur_vid} has start >= end: {start_sec} >= {end_sec}"
                )
            phase_blocks[cur_vid].append({
                "row": rnum,
                "phase_name_zh": cells["A"],
                "start_sec": start_sec,
                "end_sec": end_sec,
                "note_zh": cells.get("D", ""),
            })

    non_empty_blocks = {k: v for k, v in phase_blocks.items() if v}
    expected_indices = list(range(1, len(mp4_names) + 1))
    if sorted(non_empty_blocks) != expected_indices:
        raise ValueError(
            f"Excel non-empty video blocks {sorted(non_empty_blocks)} do not match "
            f"video file count {len(mp4_names)}"
        )

    for vid_idx in expected_indices:
        declared = declared_filenames.get(vid_idx)
        if declared and Path(declared).name != mp4_names[vid_idx - 1]:
            raise ValueError(
                f"Excel 视频 {vid_idx} filename {declared!r} != {mp4_names[vid_idx - 1]!r}"
            )
        segs = non_empty_blocks[vid_idx]
        if abs(float(segs[0]["start_sec"]) - 0.0) > 1e-6:
            raise ValueError(f"视频 {vid_idx} first phase must start at 0.0s, got {segs[0]['start_sec']}")
        for prev, nxt in zip(segs, segs[1:]):
            if abs(float(prev["end_sec"]) - float(nxt["start_sec"])) > 1e-6:
                raise ValueError(
                    f"Gap/overlap in 视频 {vid_idx} between row {prev['row']} ({prev['end_sec']}s) "
                    f"and row {nxt['row']} ({nxt['start_sec']}s)"
                )

    key_event_blocks: dict[int, list[dict[str, object]]] = {i: [] for i in expected_indices}
    if "关键事件" in sheets:
        cur_vid = None
        for rnum, cells in sheets["关键事件"]:
            col_a = cells.get("A", "")
            match = block_re.match(col_a)
            if match:
                cur_vid = int(match.group(1))
                continue
            if cur_vid is None:
                continue
            if col_a.startswith("事件名称") or col_a.startswith("跳到视频"):
                continue
            if any(col in cells for col in ("A", "B", "C")):
                if "A" not in cells or "B" not in cells:
                    raise ValueError(
                        f"Incomplete key_event row {rnum} in 视频 {cur_vid}: {cells}"
                    )
                key_event_blocks.setdefault(cur_vid, []).append({
                    "row": rnum,
                    "event_type_zh": cells["A"],
                    "sec": parse_excel_time(cells["B"]),
                    "note_zh": cells.get("C", ""),
                })

    return {"phases_by_video": non_empty_blocks, "key_events_by_video": key_event_blocks}


def derive_video_id(mp4_path: Path, video_index: int) -> str:
    """Extract VIDxxx suffix if present, otherwise fallback to VID{index:03d}."""
    match = re.search(r"_(VID\d+[A-Za-z0-9]*)$", mp4_path.stem, re.IGNORECASE)
    if match:
        return match.group(1).upper()
    return f"VID{video_index:03d}"


def infer_procedure_name(xlsx_path: Path, override: str | None = None) -> str:
    """Infer procedure name from Excel filename or return override."""
    if override:
        return override
    match = re.match(r"^病例\s*\d+\s*[-_·]\s*(.+?)(?:标注)?$", xlsx_path.stem)
    if match:
        return match.group(1).strip()
    return xlsx_path.stem


def discover_case_inputs(raw_case_dir: Path) -> tuple[Path, list[Path]]:
    """Locate raw Excel file and sorted MP4 files for a case."""
    if not raw_case_dir.is_dir():
        raise FileNotFoundError(f"Raw case directory not found: {raw_case_dir}")
    xlsx_files = sorted((raw_case_dir / "human_label").glob("*.xlsx"))
    xlsx_files = [p for p in xlsx_files if not p.name.startswith("~$")]
    if len(xlsx_files) != 1:
        raise ValueError(f"Expected exactly 1 .xlsx in {raw_case_dir / 'human_label'}, found {len(xlsx_files)}")
    mp4_files = sorted((raw_case_dir / "video").glob("*.mp4"))
    if not mp4_files:
        raise ValueError(f"No .mp4 files found in {raw_case_dir / 'video'}")
    return xlsx_files[0], mp4_files


def inspect_video_timeline(video_path: Path, ffprobe_bin: str, threads: int = 8) -> dict[str, object]:
    """Inspect real presentation timestamps of all source frames via ffprobe."""
    proc = subprocess.run(
        [
            ffprobe_bin, "-threads", str(threads), "-v", "error",
            "-select_streams", "v:0", "-show_frames",
            "-show_entries",
            "frame=best_effort_timestamp_time,pts_time,pkt_duration_time:"
            "stream=width,height,avg_frame_rate,duration:format=duration",
            "-of", "json", str(video_path),
        ],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {video_path}: {proc.stderr.strip()}")
    data = json.loads(proc.stdout)
    frames = data.get("frames", [])
    streams = data.get("streams", [])
    if not frames or not streams:
        raise RuntimeError(f"No decodable video frames in {video_path}")
    pts: list[float] = []
    for row in frames:
        val = row.get("best_effort_timestamp_time", row.get("pts_time"))
        if val is None:
            raise RuntimeError(f"Frame missing timestamp in {video_path}")
        pts.append(float(val))
    if any(not math.isfinite(t) for t in pts):
        raise RuntimeError(f"Non-finite PTS in {video_path}")
    origin = pts[0]
    times = [t - origin for t in pts]
    deltas = [b - a for a, b in zip(times, times[1:])]
    if any(d <= 0 for d in deltas):
        raise RuntimeError(f"Duplicate or out-of-order PTS in {video_path}")
    interval = statistics.median(deltas) if deltas else 0.2
    if interval > 0.2 + 1e-6:
        raise RuntimeError(f"Source FPS < 5 Hz in {video_path} (median delta={interval:.4f}s)")
    last_dur = float(frames[-1].get("pkt_duration_time") or interval)
    if last_dur <= 0 or not math.isfinite(last_dur):
        last_dur = interval
    duration = times[-1] + last_dur
    return {
        "source_frame_count": len(times),
        "duration_seconds": duration,
        "width": int(streams[0]["width"]),
        "height": int(streams[0]["height"]),
        "source_avg_frame_rate": streams[0].get("avg_frame_rate"),
        "timestamp_origin_seconds": origin,
        "frame_numbering": "zero_based_original_video_presentation_frame",
        "end_frame_is_exclusive": True,
        "times": times,
    }


def sample_5hz_frames(times: list[float], duration: float) -> list[int]:
    """Select first real source frame at/after each 0.2s grid point without duplication."""
    chosen: list[int] = []
    for idx in range(math.ceil(duration * SAMPLE_HZ)):
        frame = bisect.bisect_left(times, idx / SAMPLE_HZ - 1e-7)
        if frame < len(times) and (not chosen or chosen[-1] != frame):
            chosen.append(frame)
    return chosen


def build_select_bst(frames: list[int]) -> str:
    """Build a balanced binary search tree expression for ffmpeg's select filter."""
    if len(frames) <= 8:
        return "+".join(f"eq(n,{x})" for x in frames)
    mid = len(frames) // 2
    return f"if(lt(n,{frames[mid]}),{build_select_bst(frames[:mid])},{build_select_bst(frames[mid:])})"


def extract_5hz_original_frames(
    video_path: Path,
    sampled_frames: list[int],
    out_dir: Path,
    ffmpeg_bin: str,
    threads: int = 8,
    overwrite: bool = False,
) -> None:
    """Extract pure original-resolution 5 Hz JPEG frames named {sample_idx:06d}.jpg."""
    out_dir.mkdir(parents=True, exist_ok=True)
    expected_files = [out_dir / f"{i:06d}.jpg" for i in range(len(sampled_frames))]
    if not overwrite and all(p.is_file() and p.stat().st_size > 0 for p in expected_files):
        extra = [p for p in out_dir.glob("*.jpg") if p not in set(expected_files)]
        if not extra:
            return

    with tempfile.TemporaryDirectory(prefix=f".extract-{out_dir.name}-", dir=out_dir.parent) as tmp:
        tmp_dir = Path(tmp)
        script_path = tmp_dir / "select.ffilter"
        script_path.write_text(f"select='{build_select_bst(sampled_frames)}'", encoding="utf-8")
        proc = subprocess.run(
            [
                ffmpeg_bin, "-threads", str(threads), "-hide_banner", "-loglevel", "error",
                "-i", str(video_path),
                "-map", "0:v:0",
                "-filter_script:v", str(script_path),
                "-fps_mode", "vfr",
                "-q:v", "2",
                "-start_number", "0",
                str(tmp_dir / "%06d.jpg"),
            ],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg failed for {video_path}: {proc.stderr.strip()}")
        generated = sorted(tmp_dir.glob("*.jpg"))
        if len(generated) != len(sampled_frames):
            raise RuntimeError(
                f"Extracted frame count mismatch for {video_path}: "
                f"expected {len(sampled_frames)}, got {len(generated)}"
            )
        for existing in out_dir.glob("*.jpg"):
            existing.unlink()
        for idx, gen_path in enumerate(generated):
            gen_path.replace(out_dir / f"{idx:06d}.jpg")


def _process_video_worker(task: dict[str, object]) -> dict[str, object]:
    """Worker function for parallel per-video copy, timeline extraction, and 5 Hz frame extraction."""
    raw_mp4 = Path(str(task["raw_mp4"]))
    dst_mp4 = Path(str(task["dst_mp4"]))
    timeline_path = Path(str(task["timeline_path"]))
    frames_dir = Path(str(task["frames_dir"]))
    video_index = int(task["video_index"])
    video_id = str(task["video_id"])
    ffmpeg_bin = str(task["ffmpeg_bin"])
    ffprobe_bin = str(task["ffprobe_bin"])
    threads = int(task["threads"])
    overwrite = bool(task["overwrite"])

    raw_sha = sha256_file(raw_mp4)
    need_copy = overwrite or not dst_mp4.is_file() or dst_mp4.stat().st_size != raw_mp4.stat().st_size
    if not need_copy:
        if sha256_file(dst_mp4) != raw_sha:
            need_copy = True
    if need_copy:
        copy_file_atomic(raw_mp4, dst_mp4)
        copied_sha = sha256_file(dst_mp4)
        if copied_sha != raw_sha:
            raise RuntimeError(f"SHA256 mismatch after copying {raw_mp4} -> {dst_mp4}")

    if not overwrite and timeline_path.is_file():
        timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
    else:
        timeline = inspect_video_timeline(dst_mp4, ffprobe_bin, threads=threads)
        save_json_atomic(timeline_path, timeline)

    times = timeline["times"]
    duration_sec = float(timeline["duration_seconds"])
    sampled_frames = sample_5hz_frames(times, duration_sec)
    extract_5hz_original_frames(
        dst_mp4, sampled_frames, frames_dir, ffmpeg_bin, threads=threads, overwrite=overwrite
    )

    return {
        "video_index": video_index,
        "video_id": video_id,
        "raw_mp4": str(raw_mp4),
        "dst_mp4": str(dst_mp4),
        "sha256": raw_sha,
        "timeline_path": str(timeline_path),
        "timeline": timeline,
        "sampled_frames": sampled_frames,
    }


def update_dataset_index(out_root: Path) -> Path:
    """Scan formatted case directories and write out_root/dataset_index.json."""
    cases_summary = []
    for gt_path in sorted(out_root.glob("*/gt_case.json")):
        case_data = json.loads(gt_path.read_text(encoding="utf-8"))
        case_id = case_data["case_id"]
        videos = case_data["videos"]
        rubric_path = gt_path.parent / "gt_eval_rubric.json"
        cases_summary.append({
            "case_id": case_id,
            "procedure_name_zh": case_data["procedure_name_zh"],
            "video_count": len(videos),
            "total_duration_sec": round(sum(float(v["duration_sec"]) for v in videos), 6),
            "total_source_frames": sum(int(v["source_frame_count"]) for v in videos),
            "total_5hz_frames": sum(int(v["sampled_5hz_count"]) for v in videos),
            "phase_count": len(case_data["phases"]),
            "key_event_count": len(case_data["key_events"]),
            "gt_case_file": f"{case_id}/gt_case.json",
            "frames_manifest_file": f"{case_id}/gt_frames_5hz.jsonl",
            "gt_case_sha256": sha256_file(gt_path),
            "gt_rubric_file": f"{case_id}/gt_eval_rubric.json" if rubric_path.is_file() else None,
            "gt_rubric_sha256": sha256_file(rubric_path) if rubric_path.is_file() else None,
        })
    index_obj = {
        "benchmark_name": "laparoscopic_surgery_benchmark",
        "schema_version": SCHEMA_VERSION,
        "sampling_hz": SAMPLE_HZ,
        "cases": cases_summary,
    }
    index_path = out_root / "dataset_index.json"
    save_json_atomic(index_path, index_obj)
    return index_path


def format_case(
    case_id: str,
    raw_root: Path,
    out_root: Path,
    workers: int,
    ffprobe_threads: int,
    overwrite: bool,
    procedure_name_override: str | None = None,
) -> Path:
    """Format one raw case into gt_formatted/<case_id>/."""
    ffmpeg_bin = find_binary("ffmpeg")
    ffprobe_bin = find_binary("ffprobe")

    raw_case_dir = raw_root / case_id
    xlsx_path, mp4_files = discover_case_inputs(raw_case_dir)
    mp4_names = [p.name for p in mp4_files]
    parsed = parse_xlsx_case(xlsx_path, mp4_names)
    procedure_name_zh = infer_procedure_name(xlsx_path, procedure_name_override)
    raw_excel_sha256 = sha256_file(xlsx_path)

    case_out = out_root / case_id
    case_out.mkdir(parents=True, exist_ok=True)

    video_ids = [derive_video_id(p, i) for i, p in enumerate(mp4_files, start=1)]
    if len(set(video_ids)) != len(video_ids):
        video_ids = [f"VID{i:03d}" for i in range(1, len(mp4_files) + 1)]

    tasks = [
        {
            "video_index": i,
            "video_id": vid_id,
            "raw_mp4": str(mp4_path),
            "dst_mp4": str(case_out / "videos" / mp4_path.name),
            "timeline_path": str(case_out / "timelines" / f"{vid_id}.timeline.json"),
            "frames_dir": str(case_out / "frames_5hz" / vid_id),
            "ffmpeg_bin": ffmpeg_bin,
            "ffprobe_bin": ffprobe_bin,
            "threads": ffprobe_threads,
            "overwrite": overwrite,
        }
        for i, (mp4_path, vid_id) in enumerate(zip(mp4_files, video_ids), start=1)
    ]

    max_workers = max(1, min(workers, len(tasks)))
    print(f"[{case_id}] Processing {len(tasks)} video(s) with {max_workers} worker(s)...")
    if max_workers == 1:
        processed = [_process_video_worker(t) for t in tasks]
    else:
        with ProcessPoolExecutor(max_workers=max_workers) as pool:
            processed = list(pool.map(_process_video_worker, tasks))
    processed.sort(key=lambda item: int(item["video_index"]))

    videos_meta: list[dict[str, object]] = []
    phases_out: list[dict[str, object]] = []
    key_events_out: list[dict[str, object]] = []
    jsonl_lines: list[str] = []
    csv_rows: list[dict[str, object]] = []

    global_time_offset = 0.0
    global_frame_offset = 0
    global_5hz_offset = 0
    global_phase_seq = 0

    for item in processed:
        v_idx = int(item["video_index"])
        v_id = str(item["video_id"])
        timeline = item["timeline"]
        times: list[float] = timeline["times"]
        duration_sec = float(timeline["duration_seconds"])
        source_frame_count = int(timeline["source_frame_count"])
        sampled_frames: list[int] = item["sampled_frames"]
        sampled_count = len(sampled_frames)
        width = int(timeline["width"])
        height = int(timeline["height"])
        mp4_name = Path(str(item["dst_mp4"])).name

        raw_phases = parsed["phases_by_video"][v_idx]
        last_phase_end_sec = float(raw_phases[-1]["end_sec"])
        if last_phase_end_sec > duration_sec + 1e-6:
            raise ValueError(
                f"{case_id} {v_id}: last phase end {last_phase_end_sec}s exceeds video duration {duration_sec:.6f}s"
            )

        raw_events = parsed["key_events_by_video"].get(v_idx, [])
        for ev in raw_events:
            if float(ev["sec"]) > duration_sec + 1e-6:
                raise ValueError(
                    f"{case_id} {v_id}: key_event at {ev['sec']}s exceeds video duration {duration_sec:.6f}s"
                )

        video_phases: list[dict[str, object]] = []
        for local_p_idx, ph in enumerate(raw_phases, start=1):
            global_phase_seq += 1
            s_sec = float(ph["start_sec"])
            e_sec = float(ph["end_sec"])
            s_frame = bisect.bisect_left(times, s_sec - 1e-7)
            e_frame = (
                source_frame_count
                if e_sec >= duration_sec - 1e-7
                else bisect.bisect_left(times, e_sec - 1e-7)
            )
            s_5hz = bisect.bisect_left(sampled_frames, s_frame)
            e_5hz = bisect.bisect_left(sampled_frames, e_frame)
            phase_id = f"{case_id}_{v_id}_P{local_p_idx:02d}"
            g_start_sec = round(global_time_offset + s_sec, 6)
            g_end_sec = round(global_time_offset + e_sec, 6)

            phase_obj = {
                "phase_id": phase_id,
                "global_seq": global_phase_seq,
                "video_index": v_idx,
                "video_id": v_id,
                "phase_name_zh": ph["phase_name_zh"],
                "note_zh": ph["note_zh"],
                "local_time": {
                    "start_hms": format_hms(s_sec),
                    "end_hms": format_hms(e_sec),
                    "start_sec": s_sec,
                    "end_sec": e_sec,
                },
                "global_time": {
                    "start_sec": g_start_sec,
                    "end_sec": g_end_sec,
                },
                "source_frames": {
                    "start_frame": s_frame,
                    "end_frame": e_frame,
                },
                "frames_5hz": {
                    "start_idx": s_5hz,
                    "end_idx": e_5hz,
                    "count": e_5hz - s_5hz,
                },
                "source_ref": {
                    "sheet": "手术阶段",
                    "row": ph["row"],
                },
            }
            phases_out.append(phase_obj)
            video_phases.append(phase_obj)
            csv_rows.append({
                "case_id": case_id,
                "record_type": "phase",
                "global_seq": global_phase_seq,
                "video_index": v_idx,
                "video_id": v_id,
                "start_hms": phase_obj["local_time"]["start_hms"],
                "end_hms": phase_obj["local_time"]["end_hms"],
                "duration_sec": round(e_sec - s_sec, 3),
                "global_start_sec": g_start_sec,
                "global_end_sec": g_end_sec,
                "start_5hz_idx": s_5hz,
                "end_5hz_idx": e_5hz,
                "name_zh": ph["phase_name_zh"],
                "note_zh": ph["note_zh"],
                "source_sheet": "手术阶段",
                "source_row": ph["row"],
            })

        last_end_frame = int(video_phases[-1]["source_frames"]["end_frame"])
        last_end_5hz = int(video_phases[-1]["frames_5hz"]["end_idx"])
        if last_phase_end_sec < duration_sec - 1e-6:
            unannotated_tail: dict[str, object] | None = {
                "start_sec": last_phase_end_sec,
                "end_sec": round(duration_sec, 6),
                "start_source_frame": last_end_frame,
                "end_source_frame": source_frame_count,
                "start_5hz_idx": last_end_5hz,
                "end_5hz_idx": sampled_count,
                "reason": "human_integer_second_truncation",
            }
        else:
            unannotated_tail = None

        videos_meta.append({
            "video_index": v_idx,
            "video_id": v_id,
            "video_file": f"videos/{mp4_name}",
            "sha256": item["sha256"],
            "timeline_file": f"timelines/{v_id}.timeline.json",
            "width": width,
            "height": height,
            "duration_sec": round(duration_sec, 6),
            "source_frame_count": source_frame_count,
            "sampled_5hz_count": sampled_count,
            "global_time_offset_sec": round(global_time_offset, 6),
            "global_source_frame_offset": global_frame_offset,
            "global_5hz_idx_offset": global_5hz_offset,
            "annotated_end_sec": last_phase_end_sec,
            "unannotated_tail": unannotated_tail,
        })

        for local_e_idx, ev in enumerate(raw_events, start=1):
            ev_sec = float(ev["sec"])
            nearest_src = min(
                range(source_frame_count),
                key=lambda f: abs(times[f] - ev_sec),
            )
            nearest_5hz = min(
                range(sampled_count),
                key=lambda i: abs(times[sampled_frames[i]] - ev_sec),
            )
            g_ev_sec = round(global_time_offset + ev_sec, 6)
            ev_hms = format_hms(ev_sec)
            event_id = f"{case_id}_{v_id}_E{local_e_idx:02d}"
            ev_obj = {
                "event_id": event_id,
                "video_index": v_idx,
                "video_id": v_id,
                "event_type_zh": ev["event_type_zh"],
                "note_zh": ev["note_zh"],
                "local_time": {"hms": ev_hms, "sec": ev_sec},
                "global_time": {"sec": g_ev_sec},
                "nearest_source_frame": nearest_src,
                "nearest_5hz_idx": nearest_5hz,
                "source_ref": {"sheet": "关键事件", "row": ev["row"]},
            }
            key_events_out.append(ev_obj)
            csv_rows.append({
                "case_id": case_id,
                "record_type": "key_event",
                "global_seq": local_e_idx,
                "video_index": v_idx,
                "video_id": v_id,
                "start_hms": ev_hms,
                "end_hms": ev_hms,
                "duration_sec": 0.0,
                "global_start_sec": g_ev_sec,
                "global_end_sec": g_ev_sec,
                "start_5hz_idx": nearest_5hz,
                "end_5hz_idx": nearest_5hz,
                "name_zh": ev["event_type_zh"],
                "note_zh": ev["note_zh"],
                "source_sheet": "关键事件",
                "source_row": ev["row"],
            })

        # Map each 5 Hz frame to its phase via half-open 5 Hz index intervals.
        phase_cursor = 0
        for sample_idx, src_frame in enumerate(sampled_frames):
            while (
                phase_cursor < len(video_phases)
                and sample_idx >= int(video_phases[phase_cursor]["frames_5hz"]["end_idx"])
            ):
                phase_cursor += 1
            if (
                phase_cursor < len(video_phases)
                and int(video_phases[phase_cursor]["frames_5hz"]["start_idx"])
                <= sample_idx
                < int(video_phases[phase_cursor]["frames_5hz"]["end_idx"])
            ):
                is_annotated = True
                phase_id: str | None = str(video_phases[phase_cursor]["phase_id"])
                phase_name_zh: str | None = str(video_phases[phase_cursor]["phase_name_zh"])
            else:
                is_annotated = False
                phase_id = None
                phase_name_zh = None

            local_sec = round(times[src_frame], 6)
            global_sec = round(global_time_offset + times[src_frame], 6)
            row_json = {
                "case_id": case_id,
                "video_id": v_id,
                "sample_idx": sample_idx,
                "global_sample_idx": global_5hz_offset + sample_idx,
                "image_path": f"frames_5hz/{v_id}/{sample_idx:06d}.jpg",
                "width": width,
                "height": height,
                "source_frame": src_frame,
                "local_sec": local_sec,
                "global_sec": global_sec,
                "is_annotated": is_annotated,
                "phase_id": phase_id,
                "phase_name_zh": phase_name_zh,
            }
            jsonl_lines.append(json.dumps(row_json, ensure_ascii=False, allow_nan=False))

        global_time_offset += duration_sec
        global_frame_offset += source_frame_count
        global_5hz_offset += sampled_count

    gt_case = {
        "schema_version": SCHEMA_VERSION,
        "case_id": case_id,
        "procedure_name_zh": procedure_name_zh,
        "sampling_hz": SAMPLE_HZ,
        "raw_excel_file": f"human_label/{xlsx_path.name}",
        "raw_excel_sha256": raw_excel_sha256,
        "videos": videos_meta,
        "phases": phases_out,
        "key_events": key_events_out,
    }

    save_json_atomic(case_out / "gt_case.json", gt_case)
    save_text_atomic(case_out / "gt_frames_5hz.jsonl", "\n".join(jsonl_lines) + "\n")

    csv_fields = [
        "case_id", "record_type", "global_seq", "video_index", "video_id",
        "start_hms", "end_hms", "duration_sec", "global_start_sec", "global_end_sec",
        "start_5hz_idx", "end_5hz_idx", "name_zh", "note_zh", "source_sheet", "source_row",
    ]
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8-sig", newline="", dir=case_out, prefix=".pending-csv-", delete=False
    ) as handle:
        tmp_csv = Path(handle.name)
        writer = csv.DictWriter(handle, fieldnames=csv_fields)
        writer.writeheader()
        writer.writerows(csv_rows)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp_csv, 0o644)
    tmp_csv.replace(case_out / "gt_summary.csv")

    rubric_src = REPO_ROOT / "benchmark" / "rubrics" / f"{case_id}.rubric.json"
    if rubric_src.is_file():
        save_json_atomic(
            case_out / "gt_eval_rubric.json",
            json.loads(rubric_src.read_text(encoding="utf-8")),
        )

    index_path = update_dataset_index(out_root)
    print(
        f"[{case_id}] Formatted successfully: {len(videos_meta)} videos, "
        f"{len(phases_out)} phases, {len(key_events_out)} key_events, "
        f"{len(jsonl_lines)} 5Hz frames. Updated {index_path}."
    )
    return case_out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Format raw surgical benchmark GT data.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--case", help="Case ID to format (e.g. case_255)")
    group.add_argument("--all", action="store_true", help="Format all cases under --raw-root")
    parser.add_argument("--raw-root", type=Path, default=DEFAULT_RAW_ROOT)
    parser.add_argument("--out-root", type=Path, default=DEFAULT_OUT_ROOT)
    parser.add_argument("--workers", type=int, default=8, help="Parallel video workers per case")
    parser.add_argument("--ffprobe-threads", type=int, default=8, help="Threads per ffprobe/ffmpeg worker")
    parser.add_argument("--procedure-name", help="Optional override for procedure_name_zh")
    parser.add_argument("--overwrite", action="store_true", help="Re-copy videos and re-extract frames/timelines")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    raw_root = args.raw_root.resolve()
    out_root = args.out_root.resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    if args.all:
        cases = sorted(p.name for p in raw_root.iterdir() if p.is_dir())
        if not cases:
            raise ValueError(f"No case directories found in {raw_root}")
    else:
        cases = [args.case]

    for case_id in cases:
        format_case(
            case_id=case_id,
            raw_root=raw_root,
            out_root=out_root,
            workers=args.workers,
            ffprobe_threads=args.ffprobe_threads,
            overwrite=args.overwrite,
            procedure_name_override=args.procedure_name,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
