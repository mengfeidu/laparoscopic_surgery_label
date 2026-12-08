#!/usr/bin/env python3
"""Zero-copy importer for CholecT50 Release 2.0 into formatted benchmark GT."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any

from PIL import Image

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parents[1]
DEFAULT_RAW_ROOT = Path("/aifs4su/hansirui_3rd/zhourui/medical_dataset/CholecT50/CholecT50")
DEFAULT_OUT_ROOT = REPO_ROOT / "benchmark" / "gt_formatted"
DEFAULT_TAXONOMY_PATH = REPO_ROOT / "benchmark" / "schemas" / "phase_taxonomy.json"
DEFAULT_SPEC_PATH = REPO_ROOT / "benchmark" / "schemas" / "cholect50_spec.json"

if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from cli_progress import ProgressBar, log_banner, log_step


CHOLECT50_VAL_VIDEOS: tuple[str, ...] = ("VID08", "VID12", "VID29", "VID50", "VID78")
CHOLECT50_TEST_VIDEOS: tuple[str, ...] = (
    "VID06", "VID51", "VID10", "VID73", "VID14",
    "VID74", "VID32", "VID80", "VID42", "VID111",
)


DEFAULT_SYNONYMS: dict[str, dict[str, int]] = {
    "instrument": {
        "grasper": 0, "grasping forceps": 0, "atraumatic grasper": 0, "dissecting forceps": 0,
        "抓钳": 0, "无损伤抓钳": 0, "分离钳": 0, "把持钳": 0, "持物钳": 0,
        "bipolar": 1, "bipolar forceps": 1, "双极电凝": 1, "双极电凝钳": 1, "双极": 1,
        "hook": 2, "monopolar hook": 2, "electrocautery hook": 2,
        "电钩": 2, "单极电钩": 2, "电凝钩": 2, "电切钩": 2,
        "scissors": 3, "endoscopic scissors": 3, "laparoscopic scissors": 3,
        "剪刀": 3, "腔镜剪": 3, "腔镜剪刀": 3, "组织剪": 3,
        "clipper": 4, "clip applier": 4, "hemoclip applier": 4,
        "施夹器": 4, "血管夹": 4, "钛夹钳": 4, "生物夹钳": 4, "上夹器": 4,
        "irrigator": 5, "suction irrigator": 5, "suction-irrigator": 5, "suction": 5,
        "冲洗吸引器": 5, "吸引器": 5, "冲洗器": 5, "冲洗管": 5,
    },
    "verb": {
        "grasp": 0, "grasping": 0, "hold": 0, "clamp": 0, "抓持": 0, "夹持": 0, "固定": 0, "抓取": 0,
        "retract": 1, "retracting": 1, "expose": 1, "push": 1, "牵拉": 1, "暴露": 1, "推开": 1, "牵引": 1, "显露": 1,
        "dissect": 2, "dissecting": 2, "separate": 2, "peel": 2, "free": 2,
        "解剖": 2, "游离": 2, "分离": 2, "剥离": 2, "裸化": 2,
        "coagulate": 3, "coagulating": 3, "cauterize": 3, "hemostasis": 3,
        "电凝": 3, "凝闭": 3, "烧灼": 3, "烧灼止血": 3, "电凝止血": 3, "止血": 3,
        "clip": 4, "clipping": 4, "apply clip": 4, "施夹": 4, "夹闭": 4, "上夹": 4,
        "cut": 5, "cutting": 5, "transect": 5, "divide": 5, "剪断": 5, "离断": 5, "切断": 5, "剪开": 5,
        "aspirate": 6, "aspirating": 6, "suction": 6, "吸引": 6, "吸除": 6, "抽吸": 6,
        "irrigate": 7, "irrigating": 7, "flush": 7, "wash": 7, "冲洗": 7, "冲水": 7,
        "pack": 8, "packing": 8, "bag": 8, "装袋": 8, "置入取物袋": 8, "装入取物袋": 8,
        "null_verb": 9, "none": 9, "idle": 9, "无动作": 9, "静止": 9,
    },
    "target": {
        "gallbladder": 0, "gb": 0, "胆囊": 0, "胆囊壁": 0, "胆囊底": 0, "胆囊颈": 0, "胆囊体": 0,
        "cystic_plate": 1, "cystic plate": 1, "gallbladder bed": 1, "liver bed": 1,
        "胆囊板": 1, "胆囊床": 1,
        "cystic_duct": 2, "cystic duct": 2, "胆囊管": 2,
        "cystic_artery": 3, "cystic artery": 3, "胆囊动脉": 3,
        "cystic_pedicle": 4, "cystic pedicle": 4, "胆囊蒂": 4, "胆囊三角": 4,
        "blood_vessel": 5, "blood vessel": 5, "vessel": 5, "vein": 5, "血管": 5, "小血管": 5, "小静脉": 5,
        "fluid": 6, "blood": 6, "bile": 6, "smoke": 6, "积液": 6, "血液": 6, "积血": 6, "渗血": 6, "胆汁": 6, "冲洗液": 6, "液体": 6,
        "abdominal_wall_cavity": 7, "abdominal wall": 7, "abdominal cavity": 7, "腹壁": 7, "腹腔": 7, "戳孔": 7,
        "liver": 8, "肝脏": 8, "肝面": 8, "肝床": 8,
        "adhesion": 9, "adhesions": 9, "粘连": 9, "粘连带": 9, "周围粘连": 9,
        "omentum": 10, "greater omentum": 10, "大网膜": 10, "网膜": 10,
        "peritoneum": 11, "serosa": 11, "腹膜": 11, "浆膜": 11,
        "gut": 12, "bowel": 12, "intestine": 12, "duodenum": 12, "肠管": 12, "十二指肠": 12, "胃肠道": 12,
        "specimen_bag": 13, "specimen bag": 13, "retrieval bag": 13, "endobag": 13,
        "取物袋": 13, "标本袋": 13,
        "null_target": 14, "none": 14, "无目标": 14,
    },
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_cholect50_spec(
    raw_root: Path,
    taxonomy_path: Path = DEFAULT_TAXONOMY_PATH,
    spec_out_path: Path = DEFAULT_SPEC_PATH,
) -> dict[str, Any]:
    """Build and write benchmark/schemas/cholect50_spec.json from CholecT50 metadata."""
    labels_dir = raw_root / "labels"
    label_files = sorted(labels_dir.glob("*.json"))
    if not label_files:
        raise FileNotFoundError(f"No CholecT50 label JSONs found under {labels_dir}")

    sample = json.loads(label_files[0].read_text(encoding="utf-8"))
    cats = sample["categories"]
    taxonomy = json.loads(taxonomy_path.read_text(encoding="utf-8"))
    c50_phases = taxonomy["procedures"]["cholect50_cholecystectomy"]["phases"]

    mapping_path = raw_root / "label_mapping.txt"
    triplets: list[dict[str, Any]] = []
    if mapping_path.is_file():
        for raw_line in mapping_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [int(x.strip()) for x in line.split(",")]
            tid, iid, vid, tgid, iv_id, it_id = parts
            t_name = cats["triplet"][str(tid)]
            is_active = (vid != 9 and tgid != 14)
            triplets.append({
                "triplet_id": tid,
                "name": t_name,
                "instrument_id": iid,
                "instrument": cats["instrument"][str(iid)],
                "verb_id": vid,
                "verb": cats["verb"][str(vid)],
                "target_id": tgid,
                "target": cats["target"][str(tgid)],
                "iv_pair_id": iv_id,
                "it_pair_id": it_id,
                "is_active": is_active,
            })
    else:
        for tid_str, t_name in sorted(cats["triplet"].items(), key=lambda kv: int(kv[0])):
            tid = int(tid_str)
            i_str, v_str, tg_str = [x.strip() for x in t_name.split(",")]
            iid = next(int(k) for k, val in cats["instrument"].items() if val == i_str)
            vid = next(int(k) for k, val in cats["verb"].items() if val == v_str)
            tgid = next(int(k) for k, val in cats["target"].items() if val == tg_str)
            triplets.append({
                "triplet_id": tid,
                "name": t_name,
                "instrument_id": iid,
                "instrument": i_str,
                "verb_id": vid,
                "verb": v_str,
                "target_id": tgid,
                "target": tg_str,
                "is_active": (vid != 9 and tgid != 14),
            })

    all_video_ids = sorted(p.stem.upper() for p in label_files)
    val_vids = [v for v in CHOLECT50_VAL_VIDEOS if v in set(all_video_ids)]
    test_vids = [v for v in CHOLECT50_TEST_VIDEOS if v in set(all_video_ids)]
    val_test_vids = val_vids + test_vids
    eval_set = set(val_test_vids)
    train_vids = [v for v in all_video_ids if v not in eval_set]

    spec: dict[str, Any] = {
        "schema_version": "1.0.0",
        "dataset": "cholect50",
        "version": str(sample.get("info", {}).get("version", "2.0")),
        "procedure_code": "cholect50_cholecystectomy",
        "procedure_name_zh": "腹腔镜胆囊切除术",
        "sampling_hz": 1,
        "splits": {
            "all": all_video_ids,
            "train": train_vids,
            "val": val_vids,
            "test": test_vids,
            "val_test": val_test_vids,
        },
        "categories": {
            "instrument": {str(k): v for k, v in sorted(cats["instrument"].items(), key=lambda kv: int(kv[0]))},
            "verb": {str(k): v for k, v in sorted(cats["verb"].items(), key=lambda kv: int(kv[0]))},
            "target": {str(k): v for k, v in sorted(cats["target"].items(), key=lambda kv: int(kv[0]))},
            "phase": {
                str(ph["phase_id"]): {
                    "code": ph["code"],
                    "en_name": ph["en_name"],
                    "name_zh": ph["name_zh"],
                }
                for ph in c50_phases
            },
        },
        "active_verb_ids": [int(k) for k in sorted(cats["verb"].keys(), key=int) if int(k) != 9],
        "active_target_ids": [int(k) for k in sorted(cats["target"].keys(), key=int) if int(k) != 14],
        "null_verb_id": 9,
        "null_target_id": 14,
        "triplets": triplets,
        "hallucination_config": {
            "irreversible_verb_ids": [4, 5, 8],
            "confusable_target_pairs": [[2, 3]],
            "window_sec": 5.0,
            "weights": {"h_c1": 0.35, "h_c2": 0.45, "h_c3": 0.20},
            "default_penalty_lambda": 0.5,
        },
        "synonyms": DEFAULT_SYNONYMS,
    }
    spec_out_path.parent.mkdir(parents=True, exist_ok=True)
    spec_out_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return spec


def _atomic_symlink(target: Path, link_path: Path) -> None:
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if link_path.is_symlink():
        if link_path.resolve() == target.resolve():
            return
        link_path.unlink()
    elif link_path.exists():
        raise FileExistsError(f"Non-symlink path blocks symlink creation: {link_path}")
    os.symlink(target, link_path)


def import_cholect50(
    raw_root: Path = DEFAULT_RAW_ROOT,
    out_root: Path = DEFAULT_OUT_ROOT,
    case_id: str = "cholect50",
    taxonomy_path: Path = DEFAULT_TAXONOMY_PATH,
    spec_out_path: Path = DEFAULT_SPEC_PATH,
    quiet: bool = False,
) -> Path:
    """Import all 50 CholecT50 Release 2.0 videos using symlinks and generate gt_case.json + gt_frames_1hz.jsonl."""
    log_banner(f"CholecT50 数据集导入启动 | source={raw_root}", enabled=not quiet)
    log_step(1, 3, "生成 CholecT50 词表与三元组规范", str(spec_out_path.name), enabled=not quiet)
    spec = build_cholect50_spec(raw_root, taxonomy_path=taxonomy_path, spec_out_path=spec_out_path)

    labels_dir = raw_root / "labels"
    videos_dir = raw_root / "videos"
    label_files = sorted(labels_dir.glob("*.json"))
    phase_map = spec["categories"]["phase"]

    case_out = out_root / case_id
    frames_root = case_out / "frames_1hz"
    frames_root.mkdir(parents=True, exist_ok=True)

    videos_meta: list[dict[str, Any]] = []
    phases_out: list[dict[str, Any]] = []
    jsonl_lines: list[str] = []

    global_time_offset = 0.0
    global_frame_offset = 0
    global_phase_seq = 0

    log_step(2, 3, "解析标注与构建零拷贝 PNG 软链接", f"共 {len(label_files)} 台手术", enabled=not quiet)
    with ProgressBar(total=len(label_files), desc="  导入 CholecT50", unit="视频", enabled=not quiet) as bar:
        for v_idx, lp in enumerate(label_files, start=1):
            vid = lp.stem
            src_img_dir = videos_dir / vid
            if not src_img_dir.is_dir():
                raise FileNotFoundError(f"Missing video image directory: {src_img_dir}")
            _atomic_symlink(src_img_dir, frames_root / vid)

            data = json.loads(lp.read_text(encoding="utf-8"))
            fps = int(data.get("fps", 1))
            if fps != 1:
                raise ValueError(f"{vid}: expected fps=1, got {fps}")
            ann: dict[str, list[list[int]]] = data["annotations"]
            frame_ids = sorted((int(k) for k in ann.keys()))
            if frame_ids != list(range(len(frame_ids))):
                raise ValueError(f"{vid}: non-contiguous frame indices")

            num_frames = len(frame_ids)
            duration_sec = float(num_frames)
            video_phase_ids: list[int] = []
            frame_rows: list[dict[str, Any]] = []
            seen_sizes: set[tuple[int, int]] = set()

            for f_id in frame_ids:
                img_file = src_img_dir / f"{f_id:06d}.png"
                if not img_file.is_file():
                    raise FileNotFoundError(f"Missing image for {vid} frame {f_id}: {img_file}")
                with Image.open(img_file) as im:
                    fw, fh = im.size
                seen_sizes.add((fw, fh))
                raw_rows = ann[str(f_id)]
                if not raw_rows:
                    raise ValueError(f"{vid} frame {f_id}: empty annotation rows")
                p_id = int(raw_rows[0][14])
                if str(p_id) not in phase_map:
                    raise ValueError(f"{vid} frame {f_id}: unknown phase_id {p_id}")
                for r in raw_rows[1:]:
                    if int(r[14]) != p_id:
                        raise ValueError(f"{vid} frame {f_id}: inconsistent phase_id across rows")

                triplets_in_frame: list[dict[str, int]] = []
                seen_tids: set[int] = set()
                for r in raw_rows:
                    tid = int(r[0])
                    if tid == -1:
                        continue
                    if tid not in seen_tids:
                        seen_tids.add(tid)
                        triplets_in_frame.append({
                            "triplet_id": tid,
                            "instrument_id": int(r[1]),
                            "verb_id": int(r[7]),
                            "target_id": int(r[8]),
                        })
                is_empty = len(triplets_in_frame) == 0
                video_phase_ids.append(p_id)
                frame_rows.append({
                    "f_id": f_id,
                    "p_id": p_id,
                    "width": fw,
                    "height": fh,
                    "triplets": triplets_in_frame,
                    "is_empty": is_empty,
                })

            # Group contiguous identical phase_id into contiguous macro phase intervals
            seg_start = 0
            local_p_idx = 0
            while seg_start < num_frames:
                cur_p = video_phase_ids[seg_start]
                seg_end = seg_start + 1
                while seg_end < num_frames and video_phase_ids[seg_end] == cur_p:
                    seg_end += 1
                local_p_idx += 1
                global_phase_seq += 1
                p_meta = phase_map[str(cur_p)]
                ph_id = f"{case_id}_{vid}_P{local_p_idx:02d}"
                phases_out.append({
                    "phase_id": ph_id,
                    "global_seq": global_phase_seq,
                    "video_index": v_idx,
                    "video_id": vid,
                    "phase_num_id": cur_p,
                    "standard_phase_code": p_meta["code"],
                    "phase_name_zh": p_meta["name_zh"],
                    "en_name": p_meta["en_name"],
                    "note_zh": "",
                    "local_time": {
                        "start_sec": float(seg_start),
                        "end_sec": float(seg_end),
                    },
                    "global_time": {
                        "start_sec": round(global_time_offset + seg_start, 3),
                        "end_sec": round(global_time_offset + seg_end, 3),
                    },
                    "frames_1hz": {
                        "start_idx": seg_start,
                        "end_idx": seg_end,
                        "count": seg_end - seg_start,
                    },
                })
                for k in range(seg_start, seg_end):
                    fr = frame_rows[k]
                    jsonl_lines.append(
                        json.dumps({
                            "case_id": case_id,
                            "video_id": vid,
                            "sample_idx": fr["f_id"],
                            "global_sample_idx": global_frame_offset + fr["f_id"],
                            "image_path": f"frames_1hz/{vid}/{fr['f_id']:06d}.png",
                            "width": fr["width"],
                            "height": fr["height"],
                            "local_sec": float(fr["f_id"]),
                            "global_sec": round(global_time_offset + fr["f_id"], 3),
                            "is_annotated": True,
                            "phase_id": ph_id,
                            "phase_num_id": cur_p,
                            "standard_phase_code": p_meta["code"],
                            "phase_name_zh": p_meta["name_zh"],
                            "triplets": fr["triplets"],
                            "is_empty_frame": fr["is_empty"],
                        }, ensure_ascii=False)
                    )
                seg_start = seg_end

            primary_w, primary_h = frame_rows[-1]["width"], frame_rows[-1]["height"]
            # Prefer non-black / surgical frame majority size if mixed, else first size
            videos_meta.append({
                "video_index": v_idx,
                "video_id": vid,
                "source_dir": str(src_img_dir),
                "label_file": str(lp),
                "label_sha256": sha256_file(lp),
                "width": primary_w,
                "height": primary_h,
                "resolutions": [[w, h] for w, h in sorted(seen_sizes)],
                "duration_sec": duration_sec,
                "sampling_hz": 1,
                "sampled_frame_count": num_frames,
                "global_time_offset_sec": round(global_time_offset, 3),
                "global_frame_idx_offset": global_frame_offset,
                "annotated_end_sec": duration_sec,
            })
            global_time_offset += duration_sec
            global_frame_offset += num_frames
            bar.update(1, status=f"{vid} ({num_frames}帧, {local_p_idx}阶段)")

    gt_case_obj = {
        "schema_version": "1.1.0",
        "benchmark_mode": "cholect50",
        "case_id": case_id,
        "procedure_code": "cholect50_cholecystectomy",
        "procedure_name_zh": "腹腔镜胆囊切除术",
        "media_type": "frames_only",
        "sampling_hz": 1,
        "frames_manifest_file": "gt_frames_1hz.jsonl",
        "raw_root": str(raw_root),
        "videos": videos_meta,
        "phases": phases_out,
        "key_events": [],
    }
    gt_case_path = case_out / "gt_case.json"
    jsonl_path = case_out / "gt_frames_1hz.jsonl"
    gt_case_path.write_text(json.dumps(gt_case_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    jsonl_path.write_text("\n".join(jsonl_lines) + "\n", encoding="utf-8")

    # Update dataset_index.json without disturbing existing entries (e.g. case_255)
    log_step(3, 3, "更新 dataset_index.json 注册表", f"{len(videos_meta)} 视频 / {global_frame_offset} 帧", enabled=not quiet)
    index_path = out_root / "dataset_index.json"
    if index_path.is_file():
        index_obj = json.loads(index_path.read_text(encoding="utf-8"))
    else:
        index_obj = {
            "benchmark_name": "laparoscopic_surgery_benchmark",
            "schema_version": "1.1.0",
            "cases": [],
        }

    new_entry = {
        "case_id": case_id,
        "benchmark_mode": "cholect50",
        "procedure_code": "cholect50_cholecystectomy",
        "procedure_name_zh": "腹腔镜胆囊切除术",
        "media_type": "frames_only",
        "sampling_hz": 1,
        "video_count": len(videos_meta),
        "total_duration_sec": round(global_time_offset, 3),
        "total_frames": global_frame_offset,
        "phase_count": len(phases_out),
        "key_event_count": 0,
        "gt_case_file": f"{case_id}/gt_case.json",
        "frames_manifest_file": f"{case_id}/gt_frames_1hz.jsonl",
        "gt_case_sha256": sha256_file(gt_case_path),
        "cholect50_spec_file": "schemas/cholect50_spec.json",
    }
    cases_list = [c for c in index_obj.get("cases", []) if c.get("case_id") != case_id]
    cases_list.append(new_entry)
    index_obj["cases"] = cases_list
    index_path.write_text(json.dumps(index_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(
        f"[{case_id}] Import complete: {len(videos_meta)} videos, {global_frame_offset} frames (1 Hz PNG), "
        f"{len(phases_out)} macro phases -> {case_out}"
    )
    return case_out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Import CholecT50 dataset into benchmark/gt_formatted.")
    parser.add_argument("--raw-root", type=Path, default=DEFAULT_RAW_ROOT)
    parser.add_argument("--out-root", type=Path, default=DEFAULT_OUT_ROOT)
    parser.add_argument("--case-id", default="cholect50")
    parser.add_argument("--taxonomy", type=Path, default=DEFAULT_TAXONOMY_PATH)
    parser.add_argument("--spec-out", type=Path, default=DEFAULT_SPEC_PATH)
    parser.add_argument("--quiet", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    import_cholect50(
        raw_root=args.raw_root.resolve(),
        out_root=args.out_root.resolve(),
        case_id=args.case_id,
        taxonomy_path=args.taxonomy.resolve(),
        spec_out_path=args.spec_out.resolve(),
        quiet=args.quiet,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
