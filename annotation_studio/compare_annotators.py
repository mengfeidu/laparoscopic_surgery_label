#!/usr/bin/env python3
"""Multi-annotator blind inter-rater agreement (Cohen's kappa, L2 F1 & timestamp error, L3 triplet F1).

Designed for multi-surgeon blind annotation QC (Scientific Data / IJCARS standard):
- Preserves raw disagreements without overwriting individual expert files.
- Works with zero third-party dependencies (Python 3.10+ stdlib only).

Usage:
    # Auto-discover all expert folders under annotation_studio/guided_annotations/annotators/
    python3 annotation_studio/compare_annotators.py

    # Or specify explicit annotator directories
    python3 annotation_studio/compare_annotators.py \
      --dirs annotation_studio/guided_annotations/annotators/dr_a \
             annotation_studio/guided_annotations/annotators/dr_b \
      --l2-tol 5.0 \
      --output inter_rater_report.json
"""

from __future__ import annotations

import argparse
from collections import Counter
import itertools
import json
import math
from pathlib import Path
import statistics
from typing import Any


STUDIO_DIR = Path(__file__).resolve().parent
DEFAULT_ANNOTATORS_ROOT = STUDIO_DIR / "guided_annotations" / "annotators"


def _cohens_kappa(seq_a: list[str], seq_b: list[str]) -> float:
    n = min(len(seq_a), len(seq_b))
    if n == 0:
        return 0.0
    agree = sum(1 for a, b in zip(seq_a[:n], seq_b[:n]) if a == b)
    po = agree / n
    ca = Counter(seq_a[:n])
    cb = Counter(seq_b[:n])
    labels = set(ca) | set(cb)
    pe = sum((ca[k] / n) * (cb[k] / n) for k in labels)
    if abs(1.0 - pe) < 1e-12:
        return 1.0 if abs(po - 1.0) < 1e-12 else 0.0
    return (po - pe) / (1.0 - pe)


def _sample_l1_1hz(ann: dict[str, Any], duration_sec: int) -> list[str]:
    phases = sorted(ann.get("phases", []), key=lambda p: float(p.get("start_sec", 0.0)))
    seq = ["UNLABELED"] * max(1, duration_sec)
    for p in phases:
        code = str(p.get("standard_phase_code") or ("PENDING" if p.get("rough_pending") else "UNLABELED"))
        s = max(0, int(math.floor(float(p.get("start_sec", 0.0)))))
        e = min(len(seq), int(math.ceil(float(p.get("end_sec", 0.0)))))
        for t in range(s, e):
            seq[t] = code
    return seq


def _extract_disagreement_intervals(seq_a: list[str], seq_b: list[str]) -> list[dict[str, Any]]:
    intervals: list[dict[str, Any]] = []
    n = min(len(seq_a), len(seq_b))
    cur = None
    for t in range(n):
        if seq_a[t] != seq_b[t]:
            key = (seq_a[t], seq_b[t])
            if cur and cur["_key"] == key and cur["end_sec"] == t:
                cur["end_sec"] = t + 1
            else:
                if cur:
                    del cur["_key"]
                    intervals.append(cur)
                cur = {"start_sec": t, "end_sec": t + 1, "rater_a": key[0], "rater_b": key[1], "_key": key}
        elif cur:
            del cur["_key"]
            intervals.append(cur)
            cur = None
    if cur:
        del cur["_key"]
        intervals.append(cur)
    return intervals


def compare_l1_pair(ann_a: dict[str, Any], ann_b: dict[str, Any]) -> dict[str, Any]:
    max_end_a = max((float(p.get("end_sec", 0.0)) for p in ann_a.get("phases", [])), default=0.0)
    max_end_b = max((float(p.get("end_sec", 0.0)) for p in ann_b.get("phases", [])), default=0.0)
    dur = max(1, int(round(max(max_end_a, max_end_b))))
    seq_a = _sample_l1_1hz(ann_a, dur)
    seq_b = _sample_l1_1hz(ann_b, dur)
    acc = sum(1 for a, b in zip(seq_a, seq_b) if a == b) / dur
    kappa = _cohens_kappa(seq_a, seq_b)
    labels = sorted(set(seq_a) | set(seq_b))
    per_label_iou: dict[str, float] = {}
    for lbl in labels:
        inter = sum(1 for a, b in zip(seq_a, seq_b) if a == lbl and b == lbl)
        union = sum(1 for a, b in zip(seq_a, seq_b) if a == lbl or b == lbl)
        per_label_iou[lbl] = round(inter / union, 4) if union else 1.0
    disagreements = _extract_disagreement_intervals(seq_a, seq_b)
    return {
        "duration_sec": dur,
        "frame_accuracy": round(acc, 4),
        "cohens_kappa": round(kappa, 4),
        "mean_phase_iou": round(statistics.mean(per_label_iou.values()), 4) if per_label_iou else 0.0,
        "per_phase_iou": per_label_iou,
        "disagreement_count": len(disagreements),
        "disagreement_intervals": disagreements,
    }


def compare_l2_pair(ann_a: dict[str, Any], ann_b: dict[str, Any], tol_sec: float = 5.0) -> dict[str, Any]:
    evs_a = sorted(ann_a.get("key_events", []), key=lambda e: float(e.get("sec", 0.0)))
    evs_b = sorted(ann_b.get("key_events", []), key=lambda e: float(e.get("sec", 0.0)))

    # Greedy closest match within tol_sec for identical type_id
    used_b: set[int] = set()
    matched_pairs: list[tuple[dict[str, Any], dict[str, Any], float]] = []
    for ea in evs_a:
        ta = str(ea.get("type_id") or "")
        sa = float(ea.get("sec", 0.0))
        best_idx = -1
        best_dt = tol_sec + 1.0
        for idx, eb in enumerate(evs_b):
            if idx in used_b or str(eb.get("type_id") or "") != ta:
                continue
            dt = abs(sa - float(eb.get("sec", 0.0)))
            if dt <= tol_sec and dt < best_dt:
                best_dt = dt
                best_idx = idx
        if best_idx >= 0:
            used_b.add(best_idx)
            matched_pairs.append((ea, evs_b[best_idx], best_dt))

    tp = len(matched_pairs)
    prec = tp / len(evs_a) if evs_a else (1.0 if not evs_b else 0.0)
    rec = tp / len(evs_b) if evs_b else (1.0 if not evs_a else 0.0)
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    dts = [dt for _, _, dt in matched_pairs]

    # CVS C1/C2/C3 agreement across matched safety_checkpoint pairs
    cvs_agree = {"c1": [], "c2": [], "c3": []}
    iae_grade_matches: list[bool] = []
    for ea, eb, _ in matched_pairs:
        if isinstance(ea.get("cvs_criteria"), dict) and isinstance(eb.get("cvs_criteria"), dict):
            for k in ("c1", "c2", "c3"):
                cvs_agree[k].append(bool(ea["cvs_criteria"].get(k)) == bool(eb["cvs_criteria"].get(k)))
        ga, gb = str(ea.get("iae_grade") or "unspecified"), str(eb.get("iae_grade") or "unspecified")
        if ga != "unspecified" and gb != "unspecified":
            iae_grade_matches.append(ga == gb)

    return {
        "tolerance_sec": tol_sec,
        "count_a": len(evs_a),
        "count_b": len(evs_b),
        "matched": tp,
        "f1": round(f1, 4),
        "median_abs_time_err_sec": round(statistics.median(dts), 3) if dts else None,
        "cvs_criteria_agreement": {
            k: round(sum(vals) / len(vals), 4) for k, vals in cvs_agree.items() if vals
        },
        "iae_grade_exact_agreement": round(sum(iae_grade_matches) / len(iae_grade_matches), 4) if iae_grade_matches else None,
    }


def _triplet_key(act: dict[str, Any]) -> tuple[str, str, str] | None:
    if act.get("track") == "uncertain":
        return None
    # The studio saves *_code fields; the plain names are kept for older or imported files.
    inst = str(act.get("instrument_code") or act.get("instrument") or "")
    verb = str(act.get("action_code") or act.get("verb") or "")
    tgt = str(act.get("direct_target_code") or act.get("direct_target") or act.get("target") or "")
    if not (inst and verb and tgt):
        return None
    return (inst, verb, tgt)


def compare_l3_pair(ann_a: dict[str, Any], ann_b: dict[str, Any]) -> dict[str, Any]:
    acts_a = [a for a in ann_a.get("l3_actions", []) if _triplet_key(a)]
    acts_b = [a for a in ann_b.get("l3_actions", []) if _triplet_key(a)]
    if not acts_a and not acts_b:
        return {"count_a": 0, "count_b": 0, "triplet_f1_1hz": None}

    max_end = max(
        max((float(a.get("end_sec", 0.0)) for a in acts_a), default=0.0),
        max((float(a.get("end_sec", 0.0)) for a in acts_b), default=0.0),
    )
    dur = max(1, int(math.ceil(max_end)))
    frames_a: list[set[tuple[str, str, str]]] = [set() for _ in range(dur)]
    frames_b: list[set[tuple[str, str, str]]] = [set() for _ in range(dur)]

    for acts, grid in ((acts_a, frames_a), (acts_b, frames_b)):
        for act in acts:
            key = _triplet_key(act)
            assert key is not None
            s = max(0, int(math.floor(float(act["start_sec"]))))
            e = min(dur, int(math.ceil(float(act["end_sec"]))))
            for t in range(s, e):
                grid[t].add(key)

    tp = fp = fn = 0
    for sa, sb in zip(frames_a, frames_b):
        tp += len(sa & sb)
        fp += len(sa - sb)
        fn += len(sb - sa)
    f1 = (2 * tp / (2 * tp + fp + fn)) if (2 * tp + fp + fn) > 0 else 0.0
    return {
        "count_a": len(acts_a),
        "count_b": len(acts_b),
        "tp_1hz": tp,
        "fp_1hz": fp,
        "fn_1hz": fn,
        "triplet_f1_1hz": round(f1, 4),
    }


def compare_directories(dirs: list[Path], tol_sec: float = 5.0) -> dict[str, Any]:
    raters: dict[str, dict[str, dict[str, Any]]] = {}
    for d in dirs:
        name = d.name
        cases: dict[str, dict[str, Any]] = {}
        for p in sorted(d.glob("*.json")):
            if p.name.startswith("."):
                continue
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            cid = str(doc.get("case_id") or p.stem)
            cases[cid] = doc
        raters[name] = cases

    rater_names = sorted(raters.keys())
    all_case_ids = sorted({cid for m in raters.values() for cid in m})
    case_reports: list[dict[str, Any]] = []

    for cid in all_case_ids:
        present = [r for r in rater_names if cid in raters[r]]
        if len(present) < 2:
            continue
        pairs: list[dict[str, Any]] = []
        for ra, rb in itertools.combinations(present, 2):
            doc_a, doc_b = raters[ra][cid], raters[rb][cid]
            proc_a = (doc_a.get("l0_metadata") or {}).get("procedure_pack_id", "")
            proc_b = (doc_b.get("l0_metadata") or {}).get("procedure_pack_id", "")
            pairs.append({
                "rater_a": ra,
                "rater_b": rb,
                "procedure_match": proc_a == proc_b and bool(proc_a),
                "procedure_a": proc_a,
                "procedure_b": proc_b,
                "clinical_context_a": (doc_a.get("l0_metadata") or {}).get("clinical_context") or {},
                "clinical_context_b": (doc_b.get("l0_metadata") or {}).get("clinical_context") or {},
                "l1": compare_l1_pair(doc_a, doc_b),
                "l2": compare_l2_pair(doc_a, doc_b, tol_sec=tol_sec),
                "l3": compare_l3_pair(doc_a, doc_b),
            })
        case_reports.append({"case_id": cid, "raters": present, "pairs": pairs})

    all_pairs = [p for c in case_reports for p in c["pairs"]]
    l1_kappas = [p["l1"]["cohens_kappa"] for p in all_pairs]
    l2_f1s = [p["l2"]["f1"] for p in all_pairs]
    l3_f1s = [p["l3"]["triplet_f1_1hz"] for p in all_pairs if p["l3"]["triplet_f1_1hz"] is not None]
    proc_matches = [p["procedure_match"] for p in all_pairs]

    return {
        "raters": rater_names,
        "shared_cases": len(case_reports),
        "summary": {
            "procedure_exact_match_rate": round(sum(proc_matches) / len(proc_matches), 4) if proc_matches else None,
            "mean_l1_cohens_kappa": round(statistics.mean(l1_kappas), 4) if l1_kappas else None,
            "mean_l2_f1": round(statistics.mean(l2_f1s), 4) if l2_f1s else None,
            "mean_l3_triplet_f1_1hz": round(statistics.mean(l3_f1s), 4) if l3_f1s else None,
        },
        "cases": case_reports,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dirs", nargs="+", type=Path,
                        help="要对比的多位盲标专家目录（默认自动扫描 guided_annotations/annotators/*/）")
    parser.add_argument("--l2-tol", type=float, default=5.0, help="L2 关键点时刻匹配容差（秒，默认 5.0）")
    parser.add_argument("--output", type=Path, help="导出完整分歧与一致率报告 JSON 路径")
    args = parser.parse_args()

    dirs = args.dirs
    if not dirs:
        if DEFAULT_ANNOTATORS_ROOT.is_dir():
            dirs = sorted(p for p in DEFAULT_ANNOTATORS_ROOT.iterdir() if p.is_dir() and not p.name.startswith("."))
        else:
            dirs = []
    if len(dirs) < 2:
        raise SystemExit("至少需要 2 个专家标注目录（请传 --dirs dirA dirB，或先用 --annotator 分别盲标）。")

    report = compare_directories(dirs, tol_sec=args.l2_tol)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"已写入多人一致率报告：{args.output}")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
