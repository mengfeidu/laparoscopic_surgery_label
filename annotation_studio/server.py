#!/usr/bin/env python3
"""Local web server for Laparoscopic Surgery Annotation Studio.

Zero third-party web framework dependencies (uses Python stdlib ThreadingHTTPServer
+ Pillow + ffmpeg/ffprobe). Streams 1080p MP4 via HTTP Range requests, builds
filmstrip thumbnails + unbiased non-surgical candidate detection in background,
and exports with exact VFR PTS frame alignment to benchmark GT/Rubric/L3 schemas.
"""

from __future__ import annotations

import argparse
import bisect
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime
import hashlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import mimetypes
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import tempfile
import threading
from typing import Any
from urllib.parse import unquote, urlparse

from PIL import Image, ImageStat

STUDIO_DIR = Path(__file__).resolve().parent
REPO_ROOT = STUDIO_DIR.parent
STATIC_DIR = STUDIO_DIR / "static"
ANNOTATIONS_DIR = STUDIO_DIR / "annotations"
CACHE_DIR = STUDIO_DIR / ".cache"

if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from procedure_packs import get_all_packs  # noqa: E402


THUMB_INTERVAL_SEC = 15.0
THUMB_WIDTH = 160
THUMB_HEIGHT = 90
SAMPLE_HZ = 5


def format_hms(sec: float, with_ms: bool = False) -> str:
    sec = max(0.0, float(sec))
    total_ms = int(round(sec * 1000))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    h = total_s // 3600
    m = (total_s % 3600) // 60
    s = total_s % 60
    if with_ms:
        return f"{h:02d}:{m:02d}:{s:02d}.{ms // 100:d}"
    return f"{h:02d}:{m:02d}:{s:02d}"


def save_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=".tmp-", delete=False
    ) as fh:
        tmp = Path(fh.name)
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(path)


def derive_video_id(mp4_path: Path, idx: int) -> str:
    m = re.search(r"(VID\d+[a-z]*)", mp4_path.stem, flags=re.IGNORECASE)
    if m:
        return m.group(1).upper()
    return f"VID{idx:03d}"


def slugify_case_id(folder_name: str) -> str:
    m = re.search(r"(\d+)", folder_name)
    if "病例" in folder_name and m:
        return f"case_{m.group(1)}"
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "_", folder_name).strip("_")
    return clean or hashlib.md5(folder_name.encode("utf-8")).hexdigest()[:8]


def probe_mp4(mp4_path: Path) -> dict[str, Any]:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,avg_frame_rate,codec_name,nb_frames:format=duration,size",
        "-of",
        "json",
        str(mp4_path),
    ]
    raw = subprocess.check_output(cmd, stderr=subprocess.DEVNULL)
    data = json.loads(raw.decode("utf-8"))
    stream = data["streams"][0]
    fmt = data["format"]
    dur = float(fmt["duration"])
    afps_raw = stream.get("avg_frame_rate", "25/1")
    try:
        num, den = afps_raw.split("/")
        avg_fps = float(num) / float(den) if float(den) else 25.0
    except Exception:
        avg_fps = 25.0
    return {
        "width": int(stream.get("width", 1920)),
        "height": int(stream.get("height", 1080)),
        "codec": stream.get("codec_name", "h264"),
        "duration_sec": round(dur, 6),
        "size_bytes": int(fmt.get("size", mp4_path.stat().st_size)),
        "avg_fps": round(avg_fps, 4),
        "nb_frames": int(stream["nb_frames"]) if str(stream.get("nb_frames", "")).isdigit() else int(round(dur * avg_fps)),
    }


_TIMELINE_LOCKS_GUARD = threading.Lock()
_TIMELINE_LOCKS: dict[tuple[str, str], threading.Lock] = {}


def _timeline_lock(case_id: str, video_id: str) -> threading.Lock:
    key = (case_id, video_id)
    with _TIMELINE_LOCKS_GUARD:
        lock = _TIMELINE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _TIMELINE_LOCKS[key] = lock
        return lock


def get_exact_vfr_timeline(case_id: str, video_id: str, mp4_path: Path) -> dict[str, Any]:
    """Extract and cache presentation-order VFR PTS timestamps + 5Hz sample indices via fast packet probe."""
    tl_path = CACHE_DIR / case_id / "timelines" / f"{video_id}.timeline.json"
    st = mp4_path.stat()
    sig = [mp4_path.name, st.st_size, int(st.st_mtime)]
    with _timeline_lock(case_id, video_id):
        if tl_path.is_file():
            try:
                cached = json.loads(tl_path.read_text(encoding="utf-8"))
                if cached.get("signature") == sig:
                    return cached
            except Exception:
                pass

        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_packets",
            "-show_entries",
            "packet=pts_time,duration_time",
            "-of",
            "csv=p=0",
            str(mp4_path),
        ]
        raw = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, text=True)
        pts_vals: list[float] = []
        last_dur = 0.04
        for line in raw.splitlines():
            parts = line.strip().split(",")
            if not parts or not parts[0] or parts[0] == "N/A":
                continue
            try:
                t = float(parts[0])
                if math.isfinite(t):
                    pts_vals.append(t)
                if len(parts) > 1 and parts[1] and parts[1] != "N/A":
                    d = float(parts[1])
                    if d > 0 and math.isfinite(d):
                        last_dur = d
            except ValueError:
                continue

        pts_vals.sort()
        # Deduplicate identical PTS if any malformed packet exists
        dedup: list[float] = []
        for t in pts_vals:
            if not dedup or t > dedup[-1] + 1e-7:
                dedup.append(t)
        origin = dedup[0] if dedup else 0.0
        times = [round(t - origin, 6) for t in dedup]
        deltas = [b - a for a, b in zip(times, times[1:]) if b > a]
        median_dt = statistics.median(deltas) if deltas else last_dur
        duration = round((times[-1] + median_dt) if times else 0.0, 6)

        sampled_5hz: list[int] = []
        for idx in range(math.ceil(duration * SAMPLE_HZ)):
            f_idx = bisect.bisect_left(times, idx / SAMPLE_HZ - 1e-7)
            if f_idx < len(times) and (not sampled_5hz or sampled_5hz[-1] != f_idx):
                sampled_5hz.append(f_idx)

        tl = {
            "video_id": video_id,
            "signature": sig,
            "source_frame_count": len(times),
            "duration_seconds": duration,
            "timestamp_origin_seconds": origin,
            "frame_numbering": "zero_based_original_video_presentation_frame",
            "end_frame_is_exclusive": True,
            "times": times,
            "sampled_5hz_frames": sampled_5hz,
        }
        save_json_atomic(tl_path, tl)
        return tl


def classify_frame_non_surgical(img_path: Path) -> tuple[bool, str, dict[str, float]]:
    """Unbiased pure-pixel heuristic for out-of-body / dark / drape frames (zero VLM bias)."""
    with Image.open(img_path) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        crop = rgb.crop((int(w * 0.15), int(h * 0.15), int(w * 0.85), int(h * 0.85)))
        stat = ImageStat.Stat(crop)
        r, g, b = stat.mean[0], stat.mean[1], stat.mean[2]
        brightness = (r + g + b) / 3.0
        std_mean = sum(stat.stddev) / 3.0
        red_dominance = (r - max(g, b)) / max(brightness, 1.0)
        stats = {
            "r": round(r, 1),
            "g": round(g, 1),
            "b": round(b, 1),
            "brightness": round(brightness, 1),
            "red_dominance": round(red_dominance, 3),
        }
        if brightness < 18.0 and std_mean < 16.0:
            return True, "纯黑/极暗画面", stats
        if brightness > 235.0 and std_mean < 18.0:
            return True, "严重过曝/白屏", stats
        if red_dominance < 0.04 and (g >= r - 3.0 or b >= r - 3.0):
            return True, "疑似镜头体外/无菌单画面", stats
        return False, "", stats


class CaseRegistry:
    """Manages discovered video cases, metadata cache, and async thumbnail generation."""

    def __init__(self, search_roots: list[Path], explicit_case_dirs: list[Path] | None = None):
        self.search_roots = search_roots
        self.explicit_case_dirs = explicit_case_dirs or []
        self.cases: dict[str, dict[str, Any]] = {}
        self.thumb_jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._meta_locks: dict[str, threading.Lock] = {}
        self.discover_cases()

    def discover_cases(self) -> None:
        candidate_dirs: list[Path] = []
        for d in self.explicit_case_dirs:
            if d.is_dir():
                candidate_dirs.append(d.resolve())
        for root in self.search_roots:
            if not root.is_dir():
                continue
            mp4s_here = sorted(root.glob("*.mp4"))
            if mp4s_here:
                candidate_dirs.append(root.resolve())
            for child in sorted(root.iterdir()):
                if child.is_dir() and not child.name.startswith("."):
                    if list(child.glob("*.mp4")):
                        candidate_dirs.append(child.resolve())
                    elif (child / "videos").is_dir() and list((child / "videos").glob("*.mp4")):
                        candidate_dirs.append((child / "videos").resolve())

        seen_paths: set[Path] = set()
        for cdir in candidate_dirs:
            if cdir in seen_paths:
                continue
            seen_paths.add(cdir)
            mp4_files = sorted(p for p in cdir.glob("*.mp4") if not p.name.startswith("."))
            if not mp4_files:
                continue
            display_name = cdir.parent.name if cdir.name == "videos" else cdir.name
            case_id = slugify_case_id(display_name)
            if case_id in self.cases:
                case_id = f"{case_id}_{len(self.cases) + 1}"
            self.cases[case_id] = {
                "case_id": case_id,
                "display_name": display_name,
                "source_dir": str(cdir),
                "mp4_files": mp4_files,
                "meta": None,
            }

    def list_cases(self) -> list[dict[str, Any]]:
        out = []
        for cid, info in self.cases.items():
            ann_path = ANNOTATIONS_DIR / f"{cid}.json"
            ann_summary = None
            if ann_path.is_file():
                try:
                    d = json.loads(ann_path.read_text(encoding="utf-8"))
                    ann_summary = {
                        "updated_at": d.get("updated_at"),
                        "pack_id": d.get("pack_id"),
                        "phase_count": len(d.get("phases", [])),
                        "event_count": len(d.get("key_events", [])),
                        "l3_count": len(d.get("l3_actions", [])),
                    }
                except Exception:
                    pass
            out.append({
                "case_id": cid,
                "display_name": info["display_name"],
                "source_dir": info["source_dir"],
                "video_count": len(info["mp4_files"]),
                "annotation_summary": ann_summary,
            })
        return out

    def video_signature(self, case_id: str) -> list[list]:
        signature = []
        for path in self.cases[case_id]["mp4_files"]:
            stat = path.stat()
            signature.append([path.name, stat.st_size, int(stat.st_mtime)])
        return signature

    def get_case_meta(self, case_id: str) -> dict[str, Any]:
        info = self.cases.get(case_id)
        if not info:
            raise KeyError(case_id)
        if info["meta"] is not None:
            return info["meta"]

        with self._lock:
            case_lock = self._meta_locks.setdefault(case_id, threading.Lock())
        with case_lock:
            if info["meta"] is not None:
                return info["meta"]

            cache_file = CACHE_DIR / case_id / "meta.json"
            mp4_files: list[Path] = info["mp4_files"]
            sig = self.video_signature(case_id)

            if cache_file.is_file():
                try:
                    cached = json.loads(cache_file.read_text(encoding="utf-8"))
                    if cached.get("signature") == sig:
                        info["meta"] = cached
                        return cached
                except Exception:
                    pass

            videos = []
            seen_vids: set[str] = set()
            offset = 0.0
            for idx, mp4 in enumerate(mp4_files, start=1):
                base_vid = derive_video_id(mp4, idx)
                vid_id = base_vid
                suffix = idx
                while vid_id in seen_vids:
                    vid_id = f"{base_vid}_{suffix:02d}"
                    suffix += 1
                seen_vids.add(vid_id)
                pinfo = probe_mp4(mp4)
                dur = pinfo["duration_sec"]
                videos.append({
                    "video_index": idx,
                    "video_id": vid_id,
                    "filename": mp4.name,
                    "abs_path": str(mp4),
                    "duration_sec": dur,
                    "width": pinfo["width"],
                    "height": pinfo["height"],
                    "codec": pinfo["codec"],
                    "avg_fps": pinfo["avg_fps"],
                    "nb_frames": pinfo["nb_frames"],
                    "size_bytes": pinfo["size_bytes"],
                    "global_start_sec": round(offset, 6),
                    "global_end_sec": round(offset + dur, 6),
                })
                offset += dur

            meta = {
                "case_id": case_id,
                "display_name": info["display_name"],
                "source_dir": info["source_dir"],
                "signature": sig,
                "video_count": len(videos),
                "total_duration_sec": round(offset, 6),
                "thumb_interval_sec": THUMB_INTERVAL_SEC,
                "videos": videos,
            }
            save_json_atomic(cache_file, meta)
            info["meta"] = meta
            return meta

    def get_video_path(self, case_id: str, video_id: str) -> Path | None:
        meta = self.get_case_meta(case_id)
        for v in meta["videos"]:
            if v["video_id"] == video_id:
                return Path(v["abs_path"])
        return None

    def ensure_thumbnails_async(self, case_id: str) -> dict[str, Any]:
        meta = self.get_case_meta(case_id)
        thumbs_dir = CACHE_DIR / case_id / "thumbs"
        manifest_path = CACHE_DIR / case_id / "thumbs_manifest.json"

        with self._lock:
            job = self.thumb_jobs.get(case_id)
            if job and job["status"] == "running":
                return dict(job)
            if manifest_path.is_file():
                try:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    if manifest.get("signature") == meta["signature"]:
                        return {
                            "status": "ready",
                            "done": len(manifest["thumbs"]),
                            "total": len(manifest["thumbs"]),
                            "thumbs": manifest["thumbs"],
                            "non_surgical_candidates": manifest.get("non_surgical_candidates", []),
                        }
                except Exception:
                    pass

            tasks: list[dict[str, Any]] = []
            for v in meta["videos"]:
                dur = float(v["duration_sec"])
                t = 2.0
                while t < dur - 0.5:
                    fname = f"{v['video_id']}_{int(round(t)):05d}.jpg"
                    tasks.append({
                        "video_id": v["video_id"],
                        "mp4": v["abs_path"],
                        "local_sec": round(t, 2),
                        "global_sec": round(float(v["global_start_sec"]) + t, 2),
                        "filename": fname,
                        "out_path": str(thumbs_dir / fname),
                    })
                    t += THUMB_INTERVAL_SEC

            job = {
                "status": "running",
                "done": 0,
                "total": len(tasks),
                "thumbs": [],
                "non_surgical_candidates": [],
            }
            self.thumb_jobs[case_id] = job

        def _worker() -> None:
            thumbs_dir.mkdir(parents=True, exist_ok=True)

            def _extract_one(task: dict[str, Any]) -> dict[str, Any]:
                out_p = Path(task["out_path"])
                if not out_p.is_file():
                    cmd = [
                        "ffmpeg",
                        "-y",
                        "-v",
                        "error",
                        "-ss",
                        f"{task['local_sec']:.2f}",
                        "-i",
                        task["mp4"],
                        "-frames:v",
                        "1",
                        "-vf",
                        f"scale={THUMB_WIDTH}:{THUMB_HEIGHT}",
                        "-q:v",
                        "7",
                        str(out_p),
                    ]
                    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                is_ns = False
                reason = ""
                stats: dict[str, float] = {}
                if out_p.is_file():
                    try:
                        is_ns, reason, stats = classify_frame_non_surgical(out_p)
                    except Exception:
                        pass
                return {
                    "video_id": task["video_id"],
                    "local_sec": task["local_sec"],
                    "global_sec": task["global_sec"],
                    "url": f"/api/cases/{case_id}/thumb/{task['filename']}",
                    "is_non_surgical": is_ns,
                    "non_surgical_reason": reason,
                    "stats": stats,
                }

            results: list[dict[str, Any]] = []
            with ThreadPoolExecutor(max_workers=6) as pool:
                for res in pool.map(_extract_one, tasks):
                    results.append(res)
                    with self._lock:
                        self.thumb_jobs[case_id]["done"] = len(results)

            results.sort(key=lambda x: x["global_sec"])

            candidates: list[dict[str, Any]] = []
            cur: dict[str, Any] | None = None
            for item in results:
                if item["is_non_surgical"]:
                    g = item["global_sec"]
                    if cur is None:
                        cur = {
                            "start_sec": max(0.0, round(g - THUMB_INTERVAL_SEC / 2.0, 2)),
                            "end_sec": min(meta["total_duration_sec"], round(g + THUMB_INTERVAL_SEC / 2.0, 2)),
                            "reason": item["non_surgical_reason"],
                            "sample_count": 1,
                        }
                    elif g - cur["end_sec"] <= THUMB_INTERVAL_SEC * 1.6:
                        cur["end_sec"] = min(meta["total_duration_sec"], round(g + THUMB_INTERVAL_SEC / 2.0, 2))
                        cur["sample_count"] += 1
                    else:
                        candidates.append(cur)
                        cur = {
                            "start_sec": max(0.0, round(g - THUMB_INTERVAL_SEC / 2.0, 2)),
                            "end_sec": min(meta["total_duration_sec"], round(g + THUMB_INTERVAL_SEC / 2.0, 2)),
                            "reason": item["non_surgical_reason"],
                            "sample_count": 1,
                        }
                else:
                    if cur is not None:
                        candidates.append(cur)
                        cur = None
            if cur is not None:
                candidates.append(cur)

            manifest = {
                "case_id": case_id,
                "signature": meta["signature"],
                "interval_sec": THUMB_INTERVAL_SEC,
                "thumbs": results,
                "non_surgical_candidates": candidates,
            }
            save_json_atomic(manifest_path, manifest)
            with self._lock:
                self.thumb_jobs[case_id] = {
                    "status": "ready",
                    "done": len(results),
                    "total": len(results),
                    "thumbs": results,
                    "non_surgical_candidates": candidates,
                }

        threading.Thread(target=_worker, daemon=True).start()
        return dict(job)


def build_default_annotation(case_meta: dict[str, Any]) -> dict[str, Any]:
    total_dur = float(case_meta["total_duration_sec"])
    return {
        "schema_version": "2.1.0-studio",
        "case_id": case_meta["case_id"],
        "display_name": case_meta["display_name"],
        "pack_id": "lc_lcbde",
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "l0_metadata": {
            "annotator_name": "",
            "center_id": "",
            "device_type": "handheld_laparoscope",
            "trajectory_source": "none",
            "pipeline_predicted_procedure": "",
            "procedure_verified_by_expert": False,
            "procedure_name_zh": "腹腔镜胆囊切除 + 胆总管探查取石 / T管引流术",
            "procedure_modules": ["腹腔镜胆囊切除 (LC)", "胆总管探查 (LCBDE)", "T管引流与胆总管缝合"],
            "trocar_layout": "四孔法",
            "anatomical_variants": "",
            "video_quality_note": "",
            "annotation_source": "human_from_scratch",
        },
        "phases": [
            {
                "id": "ph_init_1",
                "start_sec": 0.0,
                "end_sec": round(total_dur, 3),
                "standard_phase_code": "",
                "phase_name_zh": "",
                "precision_tier": "routine_segment",
                "review_status": "expert_verified",
                "step_intent": "",
                "anatomy": [],
                "instruments": [],
                "findings": [],
                "exposed_landmarks": [],
                "risk_structures": [],
                "safety_check_status": "not_applicable",
                "clinical_pearl_zh": "",
                "clip_retention_note": "",
                "role_relations": [],
                "note_zh": "",
                "hallucination_traps": [],
                "is_non_surgical": False,
                "has_idle_wait": False,
            }
        ],
        "key_events": [],
        "l3_focus_windows": [],
        "l3_actions": [],
        "procedure_confirmed": False,
    }


def global_to_clip(meta: dict[str, Any], g_sec: float) -> tuple[dict[str, Any], float]:
    g_sec = max(0.0, min(float(meta["total_duration_sec"]), float(g_sec)))
    for v in meta["videos"]:
        if g_sec < float(v["global_end_sec"]) - 1e-6:
            return v, round(g_sec - float(v["global_start_sec"]), 3)
    last = meta["videos"][-1]
    return last, round(float(last["duration_sec"]), 3)


def format_relation_sentence(rel: dict[str, Any]) -> str:
    inst = (rel.get("instrument") or "").strip()
    verb = (rel.get("verb") or "").strip()
    anat = (rel.get("anatomy") or "").strip()
    detail = (rel.get("detail") or "").strip()
    core = f"使用{inst}{verb}{anat}" if inst else f"{verb}{anat}"
    return f"{core}（{detail}）" if detail else core


def export_benchmark_bundle(case_meta: dict[str, Any], ann: dict[str, Any], *,
                            output_root: Path | None = None) -> dict[str, Any]:
    """Export annotation with exact VFR PTS alignment into benchmark GT, role-bound Rubric draft, L3 actions, and CSV."""
    case_id = case_meta["case_id"]
    export_dir = (output_root or ANNOTATIONS_DIR) / "exports" / case_id
    export_dir.mkdir(parents=True, exist_ok=True)

    packs = get_all_packs()["packs"]
    pack_id = ann.get("pack_id", "lc_lcbde")
    pack = packs.get(pack_id) or next(iter(packs.values()))
    phase_def_by_code = {p["code"]: p for p in pack["phases"]}
    # The guided studio stores the L1 vocabulary separately from the procedure.
    if output_root is not None:
        procedure = ann.get("l0_metadata", {}).get("procedure_pack_id")
        pack = packs.get(procedure, pack)

    # Build exact VFR PTS timelines concurrently (cached after first export!)
    timelines_by_vid: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(case_meta["videos"])))) as pool:
        futs = {
            v["video_id"]: pool.submit(get_exact_vfr_timeline, case_id, v["video_id"], Path(v["abs_path"]))
            for v in case_meta["videos"]
        }
        for vid, fut in futs.items():
            timelines_by_vid[vid] = fut.result()

    gt_phases: list[dict[str, Any]] = []
    non_surgical_ranges: list[dict[str, Any]] = []
    rubric_phases: list[dict[str, Any]] = []
    csv_rows: list[dict[str, Any]] = []

    raw_phases = sorted(ann.get("phases", []), key=lambda p: float(p["start_sec"]))
    global_seq = 0
    per_video_counter: dict[str, int] = {}

    for v in case_meta["videos"]:
        v_id = v["video_id"]
        v_idx = int(v["video_index"])
        v_g0 = float(v["global_start_sec"])
        v_g1 = float(v["global_end_sec"])
        tl = timelines_by_vid[v_id]
        times: list[float] = tl["times"]
        src_count = int(tl["source_frame_count"])
        sampled_5hz: list[int] = tl["sampled_5hz_frames"]
        dur = float(tl["duration_seconds"]) or float(v["duration_sec"])

        for ph in raw_phases:
            p0 = max(v_g0, float(ph["start_sec"]))
            p1 = min(v_g1, float(ph["end_sec"]))
            if p1 - p0 < 0.05:
                continue
            local_s = round(p0 - v_g0, 3)
            local_e = round(p1 - v_g0, 3)
            s_frame = bisect.bisect_left(times, local_s - 1e-7) if times else 0
            e_frame = src_count if (not times or local_e >= dur - 1e-4) else bisect.bisect_left(times, local_e - 1e-7)
            s_5hz = bisect.bisect_left(sampled_5hz, s_frame) if sampled_5hz else int(round(local_s * 5))
            e_5hz = bisect.bisect_left(sampled_5hz, e_frame) if sampled_5hz else int(round(local_e * 5))

            code = ph.get("standard_phase_code") or "UNLABELED"
            is_ns = bool(ph.get("is_non_surgical")) or code == "P0_out_of_body"
            pdef = phase_def_by_code.get(code, {})
            base_name_zh = (ph.get("phase_name_zh") or "").strip() or pdef.get("name_zh", "未命名阶段")
            custom_sub = (ph.get("custom_phase_name_zh") or "").strip()
            name_zh = f"{base_name_zh}（{custom_sub}）" if (custom_sub and custom_sub not in base_name_zh) else base_name_zh

            if is_ns:
                non_surgical_ranges.append({
                    "video_index": v_idx,
                    "video_id": v_id,
                    "reason_zh": name_zh,
                    "note_zh": ph.get("note_zh", ""),
                    "local_time": {
                        "start_hms": format_hms(local_s),
                        "end_hms": format_hms(local_e),
                        "start_sec": local_s,
                        "end_sec": local_e,
                    },
                    "global_time": {"start_sec": round(p0, 3), "end_sec": round(p1, 3)},
                    "source_frames": {"start_frame": s_frame, "end_frame": e_frame},
                    "frames_5hz": {"start_idx": s_5hz, "end_idx": e_5hz, "count": max(0, e_5hz - s_5hz)},
                })
                continue

            global_seq += 1
            per_video_counter[v_id] = per_video_counter.get(v_id, 0) + 1
            phase_id = f"{case_id}_{v_id}_P{per_video_counter[v_id]:02d}"

            role_rels = ph.get("role_relations") or []
            rel_sentences = [format_relation_sentence(r) for r in role_rels if r.get("anatomy") or r.get("instrument")]

            note_parts = []
            if ph.get("step_intent"):
                note_parts.append(f"目的：{ph['step_intent']}")
            if rel_sentences:
                note_parts.append("操作关系链：" + " → ".join(rel_sentences))
            if ph.get("anatomy"):
                note_parts.append("解剖：" + "、".join(ph["anatomy"]))
            if ph.get("instruments"):
                note_parts.append("器械：" + "、".join(ph["instruments"]))
            if ph.get("findings"):
                note_parts.append("现象：" + "、".join(ph["findings"]))
            if ph.get("has_idle_wait"):
                note_parts.append("含腹腔内术野静止/配合等待期")
            if ph.get("exposed_landmarks"):
                note_parts.append("显露解剖标志：" + "、".join(ph["exposed_landmarks"]))
            if ph.get("risk_structures"):
                note_parts.append("潜在风险结构：" + "、".join(ph["risk_structures"]))
            if ph.get("safety_check_status") and ph.get("safety_check_status") != "not_applicable":
                note_parts.append(f"安全视野确认：{ph['safety_check_status']}")
            if (ph.get("clip_retention_note") or "").strip():
                note_parts.append(f"近/远端留置器械：{ph['clip_retention_note'].strip()}")
            if (ph.get("clinical_pearl_zh") or "").strip():
                note_parts.append(f"临床经验：{ph['clinical_pearl_zh'].strip()}")
            if (ph.get("note_zh") or "").strip():
                note_parts.append(f"备注：{ph['note_zh'].strip()}")
            composed_note = "；".join(note_parts)

            gt_phases.append({
                "phase_id": phase_id,
                "global_seq": global_seq,
                "video_index": v_idx,
                "video_id": v_id,
                "standard_phase_code": code,
                "phase_name_zh": name_zh,
                "precision_tier": ph.get("precision_tier") or "routine_segment",
                "review_status": ph.get("review_status") or "expert_verified",
                "note_zh": composed_note,
                "has_idle_wait": bool(ph.get("has_idle_wait")),
                "clinical_experience": {
                    "exposed_landmarks": ph.get("exposed_landmarks") or [],
                    "risk_structures": ph.get("risk_structures") or [],
                    "safety_check_status": ph.get("safety_check_status") or "not_applicable",
                    "clip_retention_note": ph.get("clip_retention_note") or "",
                    "clinical_pearl_zh": ph.get("clinical_pearl_zh") or "",
                },
                "structured_slots": {
                    "step_intent": ph.get("step_intent", ""),
                    "anatomy": ph.get("anatomy", []),
                    "instruments": ph.get("instruments", []),
                    "findings": ph.get("findings", []),
                    "role_relations": role_rels,
                    "free_note_zh": ph.get("note_zh", ""),
                },
                "local_time": {
                    "start_hms": format_hms(local_s),
                    "end_hms": format_hms(local_e),
                    "start_sec": local_s,
                    "end_sec": local_e,
                },
                "global_time": {
                    "start_sec": round(p0, 3),
                    "end_sec": round(p1, 3),
                },
                "source_frames": {
                    "start_frame": s_frame,
                    "end_frame": e_frame,
                },
                "frames_5hz": {
                    "start_idx": s_5hz,
                    "end_idx": e_5hz,
                    "count": max(0, e_5hz - s_5hz),
                },
                "source_phase_uid": ph.get("id"),
            })

            # Role-bound Rubric draft synthesis (compatible with build_rubric.py & evaluate.py)
            slots: dict[str, list[dict[str, str]]] = {
                "step_intent": [],
                "anatomy": [],
                "instruments": [],
                "actions_findings": [],
            }
            intent_text = (ph.get("step_intent") or "").strip() or name_zh
            slots["step_intent"].append({
                "item_id": "S1_1",
                "exact_1_0": intent_text,
                "partial_0_5": f"仅笼统描述接近 {pdef.get('name_zh', name_zh)} 的操作，未明确具体临床目的",
            })

            # S2 anatomy & S3 instruments: attach relation context when present!
            rel_by_anat: dict[str, list[str]] = {}
            rel_by_inst: dict[str, list[str]] = {}
            for r in role_rels:
                sent = format_relation_sentence(r)
                if r.get("anatomy"):
                    rel_by_anat.setdefault(r["anatomy"], []).append(sent)
                if r.get("instrument"):
                    rel_by_inst.setdefault(r["instrument"], []).append(sent)

            for a_i, anat in enumerate(ph.get("anatomy", []), start=1):
                ctx = "；".join(rel_by_anat.get(anat, []))
                slots["anatomy"].append({
                    "item_id": f"S2_{a_i}",
                    "exact_1_0": f"准确识别解剖目标「{anat}」并正确绑定操作关系（{ctx}）" if ctx else f"准确识别并定位解剖目标：{anat}",
                    "partial_0_5": f"识别出邻近区域组织，但未明确指出{anat}或动作绑定不完整",
                })
            for i_i, inst in enumerate(ph.get("instruments", []), start=1):
                ctx = "；".join(rel_by_inst.get(inst, []))
                slots["instruments"].append({
                    "item_id": f"S3_{i_i}",
                    "exact_1_0": f"准确识别主器械「{inst}」并绑定正确作用对象（{ctx}）" if ctx else f"准确识别并使用：{inst}",
                    "partial_0_5": f"泛称同类器械，未具体指明{inst}",
                })

            # S4 actions_findings: prioritize chronological role-bound relation statements first!
            s4_items: list[str] = list(rel_sentences) + list(ph.get("findings", []))
            if (ph.get("note_zh") or "").strip():
                s4_items.append(ph["note_zh"].strip())
            for f_i, fnd in enumerate(s4_items, start=1):
                slots["actions_findings"].append({
                    "item_id": f"S4_{f_i}",
                    "exact_1_0": fnd,
                    "partial_0_5": f"部分描述相关动作/现象，但细节或先后顺序不完整（{fnd[:18]}）",
                })

            hall_rules = []
            traps = ph.get("hallucination_traps") or []
            if traps:
                for h_i, tr in enumerate(traps, start=1):
                    htype = "anatomical_confusion" if any(k in tr for k in ("胆总管", "器官", "血管", "混淆", "解剖", "动脉", "静脉")) else (
                        "complication_fabrication" if any(k in tr for k in ("出血", "胆漏", "穿孔")) else "action_instrument_fabrication"
                    )
                    hall_rules.append({"rule_id": f"H{h_i}", "type": htype, "desc": tr})
            else:
                hall_rules = [
                    {"rule_id": "H1", "type": "anatomical_confusion", "desc": f"将本段主要操作目标误判为与{name_zh}明显冲突的其他器官或管道"},
                    {"rule_id": "H2", "type": "action_instrument_fabrication", "desc": "捏造本段未执行的不可逆操作（施夹/剪断/缝合/装袋）或颠倒因果顺序"},
                    {"rule_id": "H3", "type": "complication_fabrication", "desc": "无出血时段捏造活动性大出血抢救，或出血止血时段声称术野完全无血"},
                ]

            rubric_phases.append({
                "phase_id": phase_id,
                "global_seq": global_seq,
                "video_id": v_id,
                "standard_phase_code": code,
                "raw_phase_name_zh": name_zh,
                "raw_note_zh": composed_note,
                "slots": slots,
                "hallucination_rules": hall_rules,
            })

            csv_rows.append({
                "case_id": case_id,
                "record_type": "phase",
                "global_seq": global_seq,
                "video_index": v_idx,
                "video_id": v_id,
                "standard_phase_code": code,
                "start_hms": format_hms(local_s),
                "end_hms": format_hms(local_e),
                "duration_sec": round(local_e - local_s, 3),
                "global_start_sec": round(p0, 3),
                "global_end_sec": round(p1, 3),
                "start_5hz_idx": s_5hz,
                "end_5hz_idx": e_5hz,
                "name_zh": name_zh,
                "note_zh": composed_note,
            })

    # Helper: resolve owning L1 phase_id by timestamp so L1 <-> L2 <-> L3 always link cleanly
    raw_phases_sorted = sorted(ann.get("phases", []), key=lambda x: float(x.get("start_sec", 0.0)))

    def resolve_phase_id(g_sec: float, explicit_id: str = "") -> str:
        if explicit_id and any(p.get("id") == explicit_id for p in raw_phases_sorted):
            return explicit_id
        for p in raw_phases_sorted:
            if float(p.get("start_sec", 0.0)) - 1e-6 <= g_sec <= float(p.get("end_sec", 0.0)) + 1e-6:
                return str(p.get("id") or "")
        return ""

    # Atomic L2 Key Events with exact VFR PTS nearest frame
    gt_events: list[dict[str, Any]] = []
    ev_per_video: dict[str, int] = {}
    for ev in sorted(ann.get("key_events", []), key=lambda x: float(x["sec"])):
        v, local_s = global_to_clip(case_meta, float(ev["sec"]))
        v_id = v["video_id"]
        v_idx = int(v["video_index"])
        tl = timelines_by_vid[v_id]
        times = tl["times"]
        sampled_5hz = tl["sampled_5hz_frames"]

        if times:
            pos = bisect.bisect_left(times, local_s)
            cand = [i for i in (pos - 1, pos) if 0 <= i < len(times)]
            nearest_src = min(cand, key=lambda i: abs(times[i] - local_s)) if cand else 0
            pos5 = bisect.bisect_left(sampled_5hz, nearest_src)
            cand5 = [i for i in (pos5 - 1, pos5) if 0 <= i < len(sampled_5hz)]
            nearest_5hz = min(cand5, key=lambda i: abs(times[sampled_5hz[i]] - local_s)) if cand5 else 0
        else:
            nearest_src = int(round(local_s * float(v["avg_fps"])))
            nearest_5hz = int(round(local_s * SAMPLE_HZ))

        ev_per_video[v_id] = ev_per_video.get(v_id, 0) + 1
        ev_id = f"{case_id}_{v_id}_E{ev_per_video[v_id]:02d}"
        linked_phase = resolve_phase_id(float(ev["sec"]), str(ev.get("linked_phase_id") or ""))
        ev_obj = {
            "event_id": ev_id,
            "studio_event_id": ev.get("id", ""),
            "linked_phase_id": linked_phase,
            "video_index": v_idx,
            "video_id": v_id,
            "event_code": ev.get("type_id", "other"),
            "event_type_zh": ev.get("label_zh", "关键事件"),
            "preset_label_zh": ev.get("preset_label_zh", ""),
            "target_zh": ev.get("target_zh", ""),
            "method": ev.get("method", "unspecified"),
            "side_role": ev.get("side_role", "na"),
            "result": ev.get("result", "achieved_pass"),
            "evidence": ev.get("evidence", "direct_visible"),
            "episode_id": ev.get("episode_id", ""),
            "count": int(ev.get("count") or 1),
            "secondary_outcomes": list(ev.get("secondary_outcomes") or []),
            "cvs_criteria": dict(ev["cvs_criteria"]) if isinstance(ev.get("cvs_criteria"), dict) else None,
            "iae_grade": ev.get("iae_grade", "unspecified"),
            "iae_category": ev.get("iae_category", "unspecified"),
            "note_zh": ev.get("note_zh", ""),
            "local_time": {"hms": format_hms(local_s, with_ms=True), "sec": local_s},
            "global_time": {"hms": format_hms(float(ev["sec"]), with_ms=True), "sec": round(float(ev["sec"]), 3)},
            "nearest_source_frame": nearest_src,
            "nearest_5hz_idx": nearest_5hz,
        }
        gt_events.append(ev_obj)
        csv_rows.append({
            "case_id": case_id,
            "record_type": "key_event",
            "global_seq": ev_per_video[v_id],
            "video_index": v_idx,
            "video_id": v_id,
            "standard_phase_code": ev.get("type_id", ""),
            "start_hms": format_hms(local_s),
            "end_hms": format_hms(local_s),
            "duration_sec": 0.0,
            "global_start_sec": round(float(ev["sec"]), 3),
            "global_end_sec": round(float(ev["sec"]), 3),
            "start_5hz_idx": nearest_5hz,
            "end_5hz_idx": nearest_5hz,
            "name_zh": ev.get("label_zh", "关键事件"),
            "note_zh": " | ".join(x for x in [ev.get("target_zh", ""), ev.get("note_zh", "")] if x),
        })

    # L3 concurrent actions with closed-set target_code & exact VFR PTS frames
    l3_out = []
    for act in sorted(ann.get("l3_actions", []), key=lambda x: float(x["start_sec"])):
        v_s, ls = global_to_clip(case_meta, float(act["start_sec"]))
        v_e, le = global_to_clip(case_meta, float(act["end_sec"]))
        tl_s = timelines_by_vid[v_s["video_id"]]
        tl_e = timelines_by_vid[v_e["video_id"]]
        sf = bisect.bisect_left(tl_s["times"], ls - 1e-7) if tl_s["times"] else 0
        ef = bisect.bisect_left(tl_e["times"], le - 1e-7) if tl_e["times"] else 0
        mid_sec = 0.5 * (float(act["start_sec"]) + float(act["end_sec"]))
        linked_phase = resolve_phase_id(mid_sec, str(act.get("linked_phase_id") or ""))
        l3_out.append({
            **act,
            "linked_phase_id": linked_phase,
            "linked_event_id": str(act.get("linked_event_id") or ""),
            "start_video_id": v_s["video_id"],
            "start_local_sec": ls,
            "start_source_frame": sf,
            "end_video_id": v_e["video_id"],
            "end_local_sec": le,
            "end_source_frame": ef,
        })

    l0 = dict(ann.get("l0_metadata") or {})
    annotator_id = str(l0.get("annotator_id") or (ann.get("guide") or {}).get("annotator_id") or "").strip()
    annotator_name = str(l0.get("annotator_name") or annotator_id).strip()
    if annotator_id:
        l0["annotator_id"] = annotator_id
    if annotator_name:
        l0["annotator_name"] = annotator_name

    gt_case = {
        "schema_version": "1.2.0-studio",
        "case_id": case_id,
        "display_name": case_meta["display_name"],
        "pack_id": pack_id,
        "procedure_code": pack["procedure_code"],
        "procedure_name_zh": l0.get("procedure_name_zh") or pack["name_zh"],
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "pts_alignment": "exact_vfr_packet_pts",
        "embodied_hooks": {
            "device_type": l0.get("device_type") or "handheld_laparoscope",
            "trajectory_source": l0.get("trajectory_source") or "none",
            "subtask_layer": "phases",
            "atomic_action_layer": "actions_l3.json",
            "trajectory_tracks_file": None,
        },
        "l0_metadata": l0,
        "annotator_id": annotator_id,
        "annotator_name": annotator_name,
        "clinical_context": dict(l0.get("clinical_context") or {}),
        "videos": [
            {
                "video_index": v["video_index"],
                "video_id": v["video_id"],
                "video_file": f"videos/{v['filename']}",
                "width": v["width"],
                "height": v["height"],
                "duration_sec": timelines_by_vid[v["video_id"]]["duration_seconds"] or v["duration_sec"],
                "source_frame_count": timelines_by_vid[v["video_id"]]["source_frame_count"],
                "sampled_5hz_count": len(timelines_by_vid[v["video_id"]]["sampled_5hz_frames"]),
                "avg_fps": v["avg_fps"],
                "global_time_offset_sec": v["global_start_sec"],
            }
            for v in case_meta["videos"]
        ],
        "phases": gt_phases,
        "non_surgical_ranges": non_surgical_ranges,
        "key_events": gt_events,
    }

    rubric_draft = {
        "schema_version": "1.0.0",
        "case_id": case_id,
        "annotator_id": annotator_id,
        "annotator_name": annotator_name,
        "pack_id": pack_id,
        "procedure_code": pack["procedure_code"],
        "procedure_name_zh": gt_case["procedure_name_zh"],
        "locked": False,
        "generated_by": "annotation_studio_export_v2",
        "phases": rubric_phases,
    }

    actions_l3 = {
        "schema_version": "1.1.0-v04-l3-closedset",
        "case_id": case_id,
        "annotator_id": annotator_id,
        "annotator_name": annotator_name,
        "pack_id": pack_id,
        "focus_windows": ann.get("l3_focus_windows", []),
        "actions": [a for a in l3_out if a.get("track") != "uncertain"],
        "uncertain_ranges": [a for a in l3_out if a.get("track") == "uncertain"],
    }

    save_json_atomic(export_dir / "gt_case.json", gt_case)
    save_json_atomic(export_dir / f"{case_id}.rubric.draft.json", rubric_draft)
    save_json_atomic(export_dir / "actions_l3.json", actions_l3)

    fieldnames = [
        "case_id", "annotator_id", "record_type", "global_seq", "video_index", "video_id",
        "standard_phase_code", "start_hms", "end_hms", "duration_sec",
        "global_start_sec", "global_end_sec", "start_5hz_idx", "end_5hz_idx",
        "name_zh", "note_zh",
    ]
    for row in csv_rows:
        row["annotator_id"] = annotator_id
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8-sig", newline="", dir=export_dir, prefix=".tmp-", delete=False
    ) as fh:
        tmp_csv = Path(fh.name)
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(csv_rows)
        fh.flush()
        os.fsync(fh.fileno())
    tmp_csv.replace(export_dir / "gt_summary.csv")

    dl_prefix = f"{annotator_id}_" if annotator_id else ""
    return {
        "export_dir": str(export_dir),
        "annotator_id": annotator_id,
        "annotator_name": annotator_name,
        "pts_alignment": "exact_vfr_packet_pts",
        "phase_count": len(gt_phases),
        "non_surgical_count": len(non_surgical_ranges),
        "key_event_count": len(gt_events),
        "l3_action_count": len(actions_l3["actions"]),
        "l3_uncertain_count": len(actions_l3["uncertain_ranges"]),
        "files": [
            {"name": "gt_case.json", "download_name": f"{dl_prefix}gt_case.json",
             "url": f"/api/cases/{case_id}/export_file/gt_case.json"},
            {"name": f"{case_id}.rubric.draft.json", "download_name": f"{dl_prefix}{case_id}.rubric.draft.json",
             "url": f"/api/cases/{case_id}/export_file/{case_id}.rubric.draft.json"},
            {"name": "actions_l3.json", "download_name": f"{dl_prefix}actions_l3.json",
             "url": f"/api/cases/{case_id}/export_file/actions_l3.json"},
            {"name": "gt_summary.csv", "download_name": f"{dl_prefix}gt_summary.csv",
             "url": f"/api/cases/{case_id}/export_file/gt_summary.csv"},
        ],
    }


def make_handler(registry: CaseRegistry):
    class StudioHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            msg = fmt % args
            if "/thumb/" in msg or "/video/" in msg:
                return
            sys.stderr.write(f"[studio] {self.address_string()} {msg}\n")

        def _send_json(self, obj: Any, status: int = 200) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_file(self, path: Path, content_type: str | None = None, download_name: str | None = None) -> None:
            if not path.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "File not found")
                return
            ctype = content_type or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
            size = path.stat().st_size
            range_hdr = self.headers.get("Range")

            if range_hdr and range_hdr.startswith("bytes="):
                spec = range_hdr.split("=", 1)[1].split(",")[0].strip()
                s_str, e_str = spec.split("-", 1)
                start = int(s_str) if s_str else 0
                end = int(e_str) if e_str else size - 1
                start = max(0, min(start, size - 1))
                end = max(start, min(end, size - 1))
                length = end - start + 1
                self.send_response(HTTPStatus.PARTIAL_CONTENT)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", str(length))
                self.end_headers()
                with path.open("rb") as fh:
                    fh.seek(start)
                    rem = length
                    while rem > 0:
                        chunk = fh.read(min(1024 * 512, rem))
                        if not chunk:
                            break
                        try:
                            self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError):
                            break
                        rem -= len(chunk)
                return

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(size))
            if download_name:
                self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
            self.end_headers()
            with path.open("rb") as fh:
                while True:
                    chunk = fh.read(1024 * 512)
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        break

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)

            if path == "/" or path == "/index.html":
                self._send_file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
                return
            if path.startswith("/static/"):
                rel = path[len("/static/"):]
                target = (STATIC_DIR / rel).resolve()
                if not str(target).startswith(str(STATIC_DIR.resolve())):
                    self.send_error(HTTPStatus.FORBIDDEN)
                    return
                self._send_file(target)
                return

            if path == "/api/packs":
                self._send_json(get_all_packs())
                return

            if path == "/api/cases":
                self._send_json({"cases": registry.list_cases()})
                return

            m = re.fullmatch(r"/api/cases/([^/]+)/meta", path)
            if m:
                cid = m.group(1)
                try:
                    self._send_json(registry.get_case_meta(cid))
                except KeyError:
                    self._send_json({"error": f"Unknown case {cid}"}, status=404)
                return

            m = re.fullmatch(r"/api/cases/([^/]+)/thumbs", path)
            if m:
                cid = m.group(1)
                try:
                    self._send_json(registry.ensure_thumbnails_async(cid))
                except KeyError:
                    self._send_json({"error": f"Unknown case {cid}"}, status=404)
                return

            m = re.fullmatch(r"/api/cases/([^/]+)/thumb/([^/]+)", path)
            if m:
                cid, fname = m.group(1), m.group(2)
                tpath = (CACHE_DIR / cid / "thumbs" / fname).resolve()
                if not str(tpath).startswith(str((CACHE_DIR / cid / "thumbs").resolve())):
                    self.send_error(HTTPStatus.FORBIDDEN)
                    return
                self._send_file(tpath, "image/jpeg")
                return

            m = re.fullmatch(r"/api/cases/([^/]+)/video/([^/]+)", path)
            if m:
                cid, vid = m.group(1), m.group(2)
                vpath = registry.get_video_path(cid, vid)
                if not vpath or not vpath.is_file():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                self._send_file(vpath, "video/mp4")
                return

            m = re.fullmatch(r"/api/cases/([^/]+)/annotation", path)
            if m:
                cid = m.group(1)
                try:
                    meta = registry.get_case_meta(cid)
                except KeyError:
                    self._send_json({"error": f"Unknown case {cid}"}, status=404)
                    return
                ann_path = ANNOTATIONS_DIR / f"{cid}.json"
                if ann_path.is_file():
                    data = json.loads(ann_path.read_text(encoding="utf-8"))
                else:
                    data = build_default_annotation(meta)
                    save_json_atomic(ann_path, data)
                self._send_json(data)
                return

            m = re.fullmatch(r"/api/cases/([^/]+)/export_file/([^/]+)", path)
            if m:
                cid, fname = m.group(1), m.group(2)
                fpath = (ANNOTATIONS_DIR / "exports" / cid / fname).resolve()
                base = (ANNOTATIONS_DIR / "exports" / cid).resolve()
                if not str(fpath).startswith(str(base)):
                    self.send_error(HTTPStatus.FORBIDDEN)
                    return
                self._send_file(fpath, download_name=fname)
                return

            self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                self._send_json({"error": f"Invalid JSON: {exc}"}, status=400)
                return

            m = re.fullmatch(r"/api/cases/([^/]+)/annotation", path)
            if m:
                cid = m.group(1)
                if cid not in registry.cases:
                    self._send_json({"error": f"Unknown case {cid}"}, status=404)
                    return
                payload["case_id"] = cid
                payload["updated_at"] = datetime.now().isoformat(timespec="seconds")
                save_json_atomic(ANNOTATIONS_DIR / f"{cid}.json", payload)
                self._send_json({"ok": True, "updated_at": payload["updated_at"]})
                return

            m = re.fullmatch(r"/api/cases/([^/]+)/export", path)
            if m:
                cid = m.group(1)
                try:
                    meta = registry.get_case_meta(cid)
                except KeyError:
                    self._send_json({"error": f"Unknown case {cid}"}, status=404)
                    return
                if payload and payload.get("phases") is not None:
                    payload["case_id"] = cid
                    payload["updated_at"] = datetime.now().isoformat(timespec="seconds")
                    save_json_atomic(ANNOTATIONS_DIR / f"{cid}.json", payload)
                    ann = payload
                else:
                    ann_path = ANNOTATIONS_DIR / f"{cid}.json"
                    ann = json.loads(ann_path.read_text(encoding="utf-8")) if ann_path.is_file() else build_default_annotation(meta)
                result = export_benchmark_bundle(meta, ann)
                self._send_json({"ok": True, **result})
                return

            self.send_error(HTTPStatus.NOT_FOUND)

    return StudioHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Laparoscopic Surgery Annotation Studio Server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (use 0.0.0.0 for LAN access)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port")
    parser.add_argument("--data-root", action="append", default=[], help="Extra directory to scan for video cases")
    parser.add_argument("--case-dir", action="append", default=[], help="Explicit case folder containing *.mp4")
    args = parser.parse_args()

    search_roots = [REPO_ROOT / "data", REPO_ROOT / "benchmark" / "human_gt_raw"]
    search_roots.extend(Path(p) for p in args.data_root)
    explicit_dirs = [Path(p) for p in args.case_dir]

    ANNOTATIONS_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    registry = CaseRegistry(search_roots=search_roots, explicit_case_dirs=explicit_dirs)
    print(f"[studio] Discovered {len(registry.cases)} case(s): {list(registry.cases.keys())}")
    for cid in registry.cases:
        meta = registry.get_case_meta(cid)
        print(
            f"[studio]   - {cid} ({meta['display_name']}): "
            f"{meta['video_count']} clips, {format_hms(meta['total_duration_sec'])}"
        )

    server = ThreadingHTTPServer((args.host, args.port), make_handler(registry))
    print(f"[studio] Listening on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[studio] Shutting down...")
        server.server_close()


if __name__ == "__main__":
    main()
