#!/usr/bin/env python3
"""Evaluate predicted surgical phase annotations against formatted benchmark GT & rubric."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys
import time
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from api_client import ChatCompletionClient, DEFAULT_MODEL, REPO_ROOT
from cholect50_metrics import (
    DEFAULT_CHOLECT50_SPEC_PATH,
    compute_cholect50_action_metrics,
    convert_text_actions_to_numeric,
    load_cholect50_spec,
    normalize_action_predictions,
    resolve_cholect50_split,
)
from cli_progress import ProgressBar, log_banner, log_step
from plot_report import render_score_chart


DEFAULT_GT_ROOT = REPO_ROOT / "benchmark" / "gt_formatted"
DEFAULT_TAXONOMY_PATH = REPO_ROOT / "benchmark" / "schemas" / "phase_taxonomy.json"
UNLABELED = "UNLABELED"
OTHER_CODE = "OTHER"

UNIVERSAL_HALLUCINATION_GUIDE = {
    "H1 (anatomical_confusion)": "将本时段主要操作的目标解剖结构明显误判为其他冲突的器官、血管或管道（例如将胆囊动脉写成胆囊管、胆囊写成肠管）。",
    "H2 (action_instrument_fabrication)": "捏造本时段并未执行的不可逆操作（如施夹、剪断/离断管道、缝合打结、装袋取标本），或将关键主操作器械看错（如将剪刀离断写成电钩/超声刀烧断）。",
    "H3 (complication_fabrication)": "在无出血/胆漏/穿孔的正常时段捏造活动性出血或严重并发症抢救；或者在实际发生明显出血止血的时段反而声称术野完全洁净无血。",
}


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _load_or_call_cached(
    cache_dir: Path,
    cache_key_obj: object,
    call_fn: Any,
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    key_hash = _sha256_text(json.dumps(cache_key_obj, sort_keys=True, ensure_ascii=False))
    cache_file = cache_dir / f"{key_hash}.json"
    if cache_file.is_file():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        return cached["result"], cached.get("usage", {}), True
    result, usage = call_fn()
    cache_file.write_text(
        json.dumps({"result": result, "usage": usage}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return result, usage, False


def normalize_predictions(
    raw_phases: list[dict[str, Any]],
    videos_by_id: dict[str, dict[str, Any]],
    evaluated_video_ids: set[str],
) -> tuple[dict[str, list[dict[str, Any]]], int, int]:
    """Validity Gate: filter, clamp, sort, and trim overlapping predicted intervals."""
    invalid_dropped = 0
    overlap_trimmed = 0
    per_vid: dict[str, list[dict[str, Any]]] = {vid: [] for vid in evaluated_video_ids}

    for idx, row in enumerate(raw_phases):
        if not isinstance(row, dict):
            invalid_dropped += 1
            continue
        vid = row.get("video_id")
        if vid not in evaluated_video_ids:
            # Ignore predictions belonging to videos outside the requested evaluation scope.
            if vid not in videos_by_id:
                invalid_dropped += 1
            continue
        try:
            s_sec = float(row["start_sec"])
            e_sec = float(row["end_sec"])
        except (KeyError, TypeError, ValueError):
            invalid_dropped += 1
            continue
        if not (math.isfinite(s_sec) and math.isfinite(e_sec)) or s_sec >= e_sec:
            invalid_dropped += 1
            continue
        vid_dur = float(videos_by_id[vid]["duration_sec"])
        s_clamped = max(0.0, s_sec)
        e_clamped = min(vid_dur, e_sec)
        if s_clamped >= e_clamped - 1e-6:
            invalid_dropped += 1
            continue
        phase_name = str(row.get("phase_name_zh") or "").strip()
        desc = str(row.get("description_zh") or "").strip()
        if not phase_name and not desc:
            invalid_dropped += 1
            continue
        per_vid[vid].append({
            "pred_idx": idx,
            "video_id": vid,
            "start_sec": round(s_clamped, 6),
            "end_sec": round(e_clamped, 6),
            "phase_name_zh": phase_name or desc[:30],
            "description_zh": desc or phase_name,
            "provided_standard_phase_code": row.get("standard_phase_code"),
            "provided_phase_id": row.get("phase_id") if (isinstance(row.get("phase_id"), int) and not isinstance(row.get("phase_id"), bool)) else None,
        })

    normalized: dict[str, list[dict[str, Any]]] = {}
    for vid, segs in per_vid.items():
        segs.sort(key=lambda x: (x["start_sec"], x["end_sec"]))
        cleaned: list[dict[str, Any]] = []
        for seg in segs:
            while cleaned and seg["start_sec"] < cleaned[-1]["end_sec"] - 1e-6:
                overlap_trimmed += 1
                cleaned[-1]["end_sec"] = round(seg["start_sec"], 6)
                if cleaned[-1]["start_sec"] >= cleaned[-1]["end_sec"] - 1e-6:
                    cleaned.pop()
                else:
                    break
            if not cleaned or seg["start_sec"] >= cleaned[-1]["end_sec"] - 1e-6:
                cleaned.append(seg)
        for local_i, seg in enumerate(cleaned):
            seg["local_pred_idx"] = local_i
        normalized[vid] = cleaned

    return normalized, invalid_dropped, overlap_trimmed


def canonicalize_predicted_phases(
    normalized_by_vid: dict[str, list[dict[str, Any]]],
    procedure_name_zh: str,
    taxonomy_phases: list[dict[str, Any]],
    client: ChatCompletionClient,
    judge_model: str,
    cache_dir: Path,
    show_progress: bool = True,
    mapping_rules_zh: list[str] | None = None,
    phase_num_to_code: dict[int, str] | None = None,
    chunk_size: int = 30,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, int]]:
    """Map open-vocabulary predicted phases to standard taxonomy codes inside the evaluator (with chunking)."""
    valid_codes = {p["code"] for p in taxonomy_phases}
    allowed_codes = valid_codes | {OTHER_CODE}
    tax_desc = [
        {"code": p["code"], "name_zh": p["name_zh"], "definition_zh": p["definition_zh"]}
        for p in taxonomy_phases
    ]
    usage_tot = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0, "cache_hits": 0}

    rules_list = mapping_rules_zh or [
        "只能从给定的标准阶段码列表中选择，仅当该段描述完全不属于任何手术阶段（例如纯无关文本）时才选 OTHER。",
        "严格区分 P3（胆囊三角解剖/游离/辨认或仅预施夹，未发生实质离断）与 P4（对静脉/胆囊动脉/胆囊管实施电凝/施夹并完成实质离断）。",
        "独立成段的出血止血、大量排烟或切除后冲洗清理术野映射为 P7_hemostasis_cleaning_evacuation。",
    ]
    rules_text = "\n".join(f"{i}. {rule}" for i, rule in enumerate(rules_list, start=1))
    out_rule_idx = len(rules_list) + 1
    sys_prompt = (
        "你是手术阶段标准化映射器。根据给定手术类型的标准阶段体系，"
        "将模型输出的一组自由文本手术阶段逐条映射到最匹配的标准阶段码（standard_phase_code）。\n"
        "规则：\n"
        f"{rules_text}\n"
        f"{out_rule_idx}. 只输出一个合法 JSON 对象：{{\"mappings\": [{{\"local_pred_idx\": 0, \"standard_phase_code\": \"...\", \"reason\": \"...\"}}]}}。"
    )

    num_map = phase_num_to_code or {}
    active_vids = [(vid, segs) for vid, segs in sorted(normalized_by_vid.items()) if segs]
    with ProgressBar(total=len(active_vids), desc="  阶段归类", unit="视频", enabled=show_progress) as bar:
        for vid, segs in active_vids:
            # Direct pass-through if all segments already have valid taxonomy codes or numeric phase_ids.
            if all(seg.get("provided_standard_phase_code") in valid_codes for seg in segs):
                for seg in segs:
                    seg["standard_phase_code"] = seg["provided_standard_phase_code"]
                bar.update(1, status=f"{vid} ({len(segs)}段, 自带标准码)")
                continue
            if num_map and all(seg.get("provided_phase_id") in num_map for seg in segs):
                for seg in segs:
                    seg["standard_phase_code"] = num_map[int(seg["provided_phase_id"])]
                bar.update(1, status=f"{vid} ({len(segs)}段, 自带数字阶段ID)")
                continue

            chunks = [segs[i : i + max(1, chunk_size)] for i in range(0, len(segs), max(1, chunk_size))]
            bar.set_status(f"正在映射 {vid} ({len(segs)} 段, {len(chunks)} 批)...")
            t_req = time.monotonic()
            vid_calls = 0
            vid_hits = 0

            for chunk in chunks:
                payload_items = [
                    {
                        "local_pred_idx": seg["local_pred_idx"],
                        "start_sec": seg["start_sec"],
                        "end_sec": seg["end_sec"],
                        "phase_name_zh": seg["phase_name_zh"],
                        "description_zh": seg["description_zh"],
                    }
                    for seg in chunk
                ]
                user_payload = json.dumps(
                    {
                        "procedure_name_zh": procedure_name_zh,
                        "video_id": vid,
                        "standard_phases": tax_desc,
                        "other_code": OTHER_CODE,
                        "predicted_phases": payload_items,
                    },
                    ensure_ascii=False,
                )

                expected_idxs = {seg["local_pred_idx"] for seg in chunk}

                def validate_map(parsed: dict[str, Any], _expected: set[int] = expected_idxs) -> dict[str, Any]:
                    mappings = parsed.get("mappings")
                    if not isinstance(mappings, list):
                        raise ValueError("Missing 'mappings' list")
                    seen: set[int] = set()
                    for row in mappings:
                        if not isinstance(row, dict):
                            raise ValueError("Mapping item must be an object")
                        idx = int(row["local_pred_idx"])
                        code = str(row.get("standard_phase_code", "")).strip()
                        if code not in allowed_codes:
                            raise ValueError(f"Invalid standard_phase_code: {code!r}")
                        if idx in seen:
                            raise ValueError(f"Duplicate local_pred_idx: {idx}")
                        seen.add(idx)
                    if seen != _expected:
                        raise ValueError(f"Mapped indices {sorted(seen)} != expected {sorted(_expected)}")
                    return parsed

                messages = [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_payload},
                ]
                result, usage, is_hit = _load_or_call_cached(
                    cache_dir,
                    {"task": "canonicalize", "judge_model": judge_model, "messages": messages},
                    lambda _msgs=messages, _val=validate_map: client.complete_json(
                        _msgs, model=judge_model, max_tokens=2048, validator=_val
                    ),
                )
                if is_hit:
                    usage_tot["cache_hits"] += 1
                    vid_hits += 1
                else:
                    usage_tot["calls"] += 1
                    vid_calls += 1
                    usage_tot["prompt_tokens"] += int(usage.get("prompt_tokens", 0))
                    usage_tot["completion_tokens"] += int(usage.get("completion_tokens", 0))

                code_by_idx = {int(r["local_pred_idx"]): str(r["standard_phase_code"]).strip() for r in result["mappings"]}
                for seg in chunk:
                    seg["standard_phase_code"] = code_by_idx[seg["local_pred_idx"]]

            dt = time.monotonic() - t_req
            tag = "CACHE" if vid_calls == 0 else (f"API {dt:.2f}s" if vid_hits == 0 else f"混合 {dt:.2f}s")
            bar.update(1, status=f"{vid} ({len(segs)}段/{len(chunks)}批, {tag})")

    return normalized_by_vid, usage_tot


def _macro_f1(y_true: list[str], y_pred: list[str], classes: list[str]) -> float:
    if not classes:
        return 0.0
    f1s: list[float] = []
    for cls in classes:
        tp = sum(1 for t, p in zip(y_true, y_pred) if t == cls and p == cls)
        fp = sum(1 for t, p in zip(y_true, y_pred) if t != cls and p == cls)
        fn = sum(1 for t, p in zip(y_true, y_pred) if t == cls and p != cls)
        denom = 2 * tp + fp + fn
        f1s.append((2.0 * tp / denom) if denom > 0 else 0.0)
    return sum(f1s) / len(f1s)


def _compress_runs(seq: list[str]) -> list[str]:
    out: list[str] = []
    for item in seq:
        if not out or out[-1] != item:
            out.append(item)
    return out


def _extract_intervals(seq: list[str], ignore_labels: set[str] | None = None) -> list[tuple[str, int, int]]:
    ignore = ignore_labels or set()
    intervals: list[tuple[str, int, int]] = []
    start = 0
    for i in range(1, len(seq) + 1):
        if i == len(seq) or seq[i] != seq[start]:
            lbl = seq[start]
            if lbl not in ignore:
                intervals.append((lbl, start, i))
            start = i
    return intervals


def _levenshtein(a: list[str], b: list[str]) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def compute_temporal_metrics(
    gt_phases_by_vid: dict[str, list[dict[str, Any]]],
    pred_by_vid: dict[str, list[dict[str, Any]]],
    annotated_frames_by_vid: dict[str, list[dict[str, Any]]],
    buffer_sec: float = 5.0,
    iou_threshold: float = 0.25,
) -> dict[str, Any]:
    """Compute deterministic temporal segmentation metrics on is_annotated=True 5 Hz frames."""
    all_gt_strict: list[str] = []
    all_gt_relaxed: list[str] = []
    all_pred: list[str] = []

    gt_intervals_all: list[tuple[str, str, int, int]] = []
    pred_intervals_all: list[tuple[str, str, int, int]] = []
    edit_weighted_sum = 0.0
    edit_weight_total = 0

    for vid in sorted(annotated_frames_by_vid.keys()):
        frames = annotated_frames_by_vid[vid]
        gt_phases = gt_phases_by_vid.get(vid, [])
        pred_segs = pred_by_vid.get(vid, [])
        gt_code_by_phase_id = {p["phase_id"]: p["standard_phase_code"] for p in gt_phases}

        # Transitions between consecutive GT phases with different standard_phase_code.
        transitions: list[tuple[str, str, float]] = []
        for p1, p2 in zip(gt_phases, gt_phases[1:]):
            c1, c2 = p1["standard_phase_code"], p2["standard_phase_code"]
            if c1 != c2:
                transitions.append((c1, c2, float(p1["local_time"]["end_sec"])))

        vid_gt_seq: list[str] = []
        vid_pred_seq: list[str] = []
        pred_cursor = 0

        for f in frames:
            t_sec = float(f["local_sec"])
            gt_code = gt_code_by_phase_id[f["phase_id"]]
            while pred_cursor < len(pred_segs) and t_sec >= float(pred_segs[pred_cursor]["end_sec"]) - 1e-7:
                pred_cursor += 1
            if (
                pred_cursor < len(pred_segs)
                and float(pred_segs[pred_cursor]["start_sec"]) - 1e-7 <= t_sec < float(pred_segs[pred_cursor]["end_sec"]) - 1e-7
            ):
                pred_code = str(pred_segs[pred_cursor]["standard_phase_code"])
            else:
                pred_code = UNLABELED

            eff_gt = gt_code
            if pred_code not in {UNLABELED, OTHER_CODE}:
                for c_before, c_after, t_trans in transitions:
                    if abs(t_sec - t_trans) <= buffer_sec + 1e-6 and pred_code in {c_before, c_after}:
                        eff_gt = pred_code
                        break

            vid_gt_seq.append(gt_code)
            vid_pred_seq.append(pred_code)
            all_gt_strict.append(gt_code)
            all_gt_relaxed.append(eff_gt)
            all_pred.append(pred_code)

        for lbl, s_i, e_i in _extract_intervals(vid_gt_seq):
            gt_intervals_all.append((vid, lbl, s_i, e_i))
        for lbl, s_i, e_i in _extract_intervals(vid_pred_seq, ignore_labels={UNLABELED}):
            pred_intervals_all.append((vid, lbl, s_i, e_i))

        gt_runs = _compress_runs(vid_gt_seq)
        pred_runs = _compress_runs(vid_pred_seq)
        if gt_runs:
            dist = _levenshtein(pred_runs, gt_runs)
            vid_edit = max(0.0, 1.0 - dist / max(len(pred_runs), len(gt_runs)))
            edit_weighted_sum += vid_edit * len(gt_runs)
            edit_weight_total += len(gt_runs)

    total_frames = len(all_gt_strict)
    strict_frame_acc = (
        sum(1 for g, p in zip(all_gt_strict, all_pred) if g == p) / total_frames
        if total_frames > 0
        else 0.0
    )
    unlabeled_ratio = (
        sum(1 for p in all_pred if p == UNLABELED) / total_frames
        if total_frames > 0
        else 0.0
    )

    present_classes = sorted(set(all_gt_strict))
    relaxed_macro_f1_5s = _macro_f1(all_gt_relaxed, all_pred, present_classes)

    # Segmental F1@25 (greedy max-IoU 1-to-1 matching per (video_id, class))
    tp_total = 0
    fp_total = 0
    fn_total = 0
    all_seg_keys = {(v, c) for v, c, _, _ in gt_intervals_all} | {(v, c) for v, c, _, _ in pred_intervals_all}
    for v, c in sorted(all_seg_keys):
        g_list = [(s, e) for vv, cc, s, e in gt_intervals_all if vv == v and cc == c]
        p_list = [(s, e) for vv, cc, s, e in pred_intervals_all if vv == v and cc == c]
        candidates: list[tuple[float, int, int]] = []
        for pi, (ps, pe) in enumerate(p_list):
            for gi, (gs, ge) in enumerate(g_list):
                inter = min(pe, ge) - max(ps, gs)
                if inter <= 0:
                    continue
                union = max(pe, ge) - min(ps, gs)
                iou = inter / union
                if iou >= iou_threshold:
                    candidates.append((iou, pi, gi))
        candidates.sort(key=lambda x: x[0], reverse=True)
        matched_p: set[int] = set()
        matched_g: set[int] = set()
        for _, pi, gi in candidates:
            if pi not in matched_p and gi not in matched_g:
                matched_p.add(pi)
                matched_g.add(gi)
        tp = len(matched_p)
        tp_total += tp
        fp_total += len(p_list) - tp
        fn_total += len(g_list) - tp

    seg_denom = 2 * tp_total + fp_total + fn_total
    segmental_f1_25 = (2.0 * tp_total / seg_denom) if seg_denom > 0 else 1.0
    edit_score = (edit_weighted_sum / edit_weight_total) if edit_weight_total > 0 else 0.0

    temporal_score = round(
        100.0 * (0.5 * relaxed_macro_f1_5s + 0.3 * segmental_f1_25 + 0.2 * edit_score), 2
    )

    per_class_f1 = {}
    jaccard_list: list[float] = []
    for cls in present_classes:
        tp = sum(1 for t, p in zip(all_gt_relaxed, all_pred) if t == cls and p == cls)
        fp = sum(1 for t, p in zip(all_gt_relaxed, all_pred) if t != cls and p == cls)
        fn = sum(1 for t, p in zip(all_gt_relaxed, all_pred) if t == cls and p != cls)
        denom = 2 * tp + fp + fn
        per_class_f1[cls] = round((2.0 * tp / denom) if denom > 0 else 0.0, 4)

        tp_s = sum(1 for t, p in zip(all_gt_strict, all_pred) if t == cls and p == cls)
        fp_s = sum(1 for t, p in zip(all_gt_strict, all_pred) if t != cls and p == cls)
        fn_s = sum(1 for t, p in zip(all_gt_strict, all_pred) if t == cls and p != cls)
        j_denom = tp_s + fp_s + fn_s
        jaccard_list.append((tp_s / j_denom) if j_denom > 0 else 0.0)

    phase_macro_jaccard = (sum(jaccard_list) / len(jaccard_list)) if jaccard_list else 0.0

    return {
        "temporal_score": temporal_score,
        "temporal_metrics": {
            "relaxed_macro_f1_5s": round(relaxed_macro_f1_5s, 4),
            "segmental_f1_25": round(segmental_f1_25, 4),
            "edit_score": round(edit_score, 4),
            "phase_macro_jaccard": round(phase_macro_jaccard, 4),
        },
        "per_class_relaxed_f1_5s": per_class_f1,
        "strict_frame_acc": round(strict_frame_acc, 4),
        "unlabeled_ratio": round(unlabeled_ratio, 4),
    }


def match_predictions_to_gt_phase(
    gt_start: float,
    gt_end: float,
    pred_segs: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], float]:
    """Select predicted segments with significant overlap (>=2s or >=30% of pred) and compute coverage c_k."""
    gt_dur = max(1e-9, gt_end - gt_start)
    matched: list[dict[str, Any]] = []
    overlap_sum = 0.0
    for seg in pred_segs:
        ps, pe = float(seg["start_sec"]), float(seg["end_sec"])
        inter = min(pe, gt_end) - max(ps, gt_start)
        if inter <= 0.0:
            continue
        p_dur = max(1e-9, pe - ps)
        if inter >= 2.0 - 1e-6 or (inter / p_dur) >= 0.30 - 1e-6:
            matched.append({**seg, "overlap_sec": round(inter, 3)})
            overlap_sum += inter
    c_k = min(1.0, overlap_sum / gt_dur)
    return matched, round(c_k, 6)


def compute_phase_clinical_score(
    c_k: float,
    alpha_k: float,
    item_scores: list[float],
    hallucinations_triggered: int,
) -> tuple[float, float]:
    """Compute raw recall R_k and coherence-/hallucination-adjusted phase content score S_content,k."""
    if alpha_k not in {0.0, 0.5, 1.0}:
        raise ValueError(f"alpha_k must be 0.0, 0.5, or 1.0, got {alpha_k}")
    if c_k <= 0.0 or not item_scores:
        return 0.0, 0.0
    r_k = sum(item_scores) / len(item_scores)
    penalty = max(0.0, 1.0 - 0.3 * hallucinations_triggered)
    return round(r_k, 6), round(c_k * alpha_k * r_k * penalty, 6)


def _judge_single_phase(
    gt_phase: dict[str, Any],
    rubric_phase: dict[str, Any],
    matched_preds: list[dict[str, Any]],
    c_k: float,
    client: ChatCompletionClient,
    judge_model: str,
    cache_dir: Path,
) -> tuple[dict[str, Any], dict[str, int]]:
    """Evaluate one GT phase against its locked 4-slot rubric, coherence, & hallucination rules."""
    slots = rubric_phase["slots"]
    flat_items: list[dict[str, Any]] = []
    for slot_name in ("step_intent", "anatomy", "instruments", "actions_findings"):
        for item in slots[slot_name]:
            flat_items.append({"slot": slot_name, **item})

    rules = rubric_phase["hallucination_rules"]

    if not matched_preds or c_k <= 0.0:
        detail = {
            "phase_id": gt_phase["phase_id"],
            "global_seq": gt_phase["global_seq"],
            "video_id": gt_phase["video_id"],
            "raw_phase_name_zh": gt_phase["phase_name_zh"],
            "standard_phase_code": rubric_phase["standard_phase_code"],
            "start_sec": float(gt_phase["local_time"]["start_sec"]),
            "end_sec": float(gt_phase["local_time"]["end_sec"]),
            "coverage_c_k": 0.0,
            "coherence_alpha_k": 0.0,
            "coherence_reason": "未覆盖",
            "raw_recall_r_k": 0.0,
            "hallucinations_triggered": [],
            "phase_content_score": 0.0,
            "matched_pred_segments": 0,
            "item_results": [
                {"item_id": it["item_id"], "slot": it["slot"], "score": 0.0, "evidence": "未覆盖"}
                for it in flat_items
            ],
            "hallucination_results": [
                {"rule_id": r["rule_id"], "type": r["type"], "triggered": False, "evidence": ""}
                for r in rules
            ],
        }
        return detail, {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0, "cache_hits": 0}

    sys_prompt = (
        "你是严格的腹腔镜手术临床标注质控裁判。你只负责对照给定的锁定评分细则（Rubric），"
        "对模型在对应时段内的预测文本做关系绑定核查、阶段整体语义自洽判定与幻觉判定，不需要做任何加权计算。\n\n"
        "【四槽位核查规则（强制关系绑定计分）】\n"
        "- 对每条待核查项 item_id：\n"
        "  - 关系绑定前置要求：严禁对 anatomy（解剖目标）和 instruments（器械与耗材）做孤立词面凑词给分！"
        "只有当该解剖结构或器械在预测文本中绑定了正确的动作角色、器械–目标配对关系、因果先后顺序与结果极性时，"
        "才可给 1.0（或满足非 null 的 partial_0_5 时给 0.5）；若词面虽出现但主谓宾颠倒、张冠李戴"
        "（如器械作用到错误解剖结构）、因果顺序反转或否定/完成极性相反，一律判 0.0。"
        "step_intent 与 actions_findings 同样必须核查动作主体、作用对象、因果顺序与结果极性。\n"
        "  - 1.0：在满足上述关系绑定正确的前提下，模型文本准确命中 exact_1_0 的临床语义"
        "（允许医学同义词，如“电凝钩”=“单极电钩”、“夹闭并剪断”=“夹闭离断”）。\n"
        "  - 0.5：仅当该项提供了非 null 的 partial_0_5 标准，且在满足关系绑定前提下符合该部分命中/上位词描述时给 0.5；"
        "若 partial_0_5 为 null，严禁给 0.5，只能给 1.0 或 0.0。\n"
        "  - 0.0：未提及、遗漏、表述错误/冲突，或仅凑词但语义/角色绑定错误。\n\n"
        "【阶段整体语义自洽系数 semantic_coherence（三档离散判定）】\n"
        "结合 gt_reference 与按时间排列的 model_predictions_in_span，判定本阶段预测文本整体句意与时序逻辑自洽度：\n"
        "- 1.0（语义完全自洽）：主谓宾配对、关键动作先后因果顺序（如先暴露/施夹再剪断）及结果极性完全准确，"
        "各预测子段之间无自相矛盾或荒谬混杂。\n"
        "- 0.5（局部自洽但掺杂混乱）：部分预测子段的核心操作与逻辑正确，但同一 GT 阶段时段内混入了前后矛盾、"
        "顺序错乱或明显荒谬的其他子段描述。\n"
        "- 0.0（核心句意错误/颠倒 — 一票否决）：主谓宾角色颠倒、不可逆步骤因果顺序反转（如先剪断血管再施夹）、"
        "否定/完成极性反转，或整段语义完全违背外科逻辑。\n"
        "输出 {\"score\": 1.0 | 0.5 | 0.0, \"reason\": \"简短中文判定理由\"}。\n\n"
        "【三类严重幻觉红线（通用定义 + 本段高危点）】\n"
        f"- H1 (anatomical_confusion): {UNIVERSAL_HALLUCINATION_GUIDE['H1 (anatomical_confusion)']}\n"
        f"- H2 (action_instrument_fabrication): {UNIVERSAL_HALLUCINATION_GUIDE['H2 (action_instrument_fabrication)']}\n"
        f"- H3 (complication_fabrication): {UNIVERSAL_HALLUCINATION_GUIDE['H3 (complication_fabrication)']}\n"
        "每条规则中的 desc 给出了本阶段最典型的高危陷阱；只要模型文本触发了通用定义（尤其是命中本段 desc 所指陷阱），"
        "就判定 triggered=true 并摘录冲突原文作为 evidence；未触发则 triggered=false、evidence=\"\"。\n\n"
        "【输出要求】\n"
        "只输出一个合法 JSON 对象："
        "{\"semantic_coherence\": {\"score\": 1.0, \"reason\": \"...\"}, "
        "\"items\": [{\"item_id\": \"...\", \"score\": 1.0, \"evidence\": \"...\"}], "
        "\"hallucinations\": [{\"rule_id\": \"H1\", \"triggered\": false, \"evidence\": \"\"}]}"
    )

    user_payload = json.dumps(
        {
            "phase_id": gt_phase["phase_id"],
            "gt_phase_span_sec": [gt_phase["local_time"]["start_sec"], gt_phase["local_time"]["end_sec"]],
            "gt_reference": {
                "raw_phase_name_zh": rubric_phase["raw_phase_name_zh"],
                "raw_note_zh": rubric_phase["raw_note_zh"],
            },
            "rubric_items": flat_items,
            "hallucination_rules": rules,
            "model_predictions_in_span": [
                {
                    "start_sec": p["start_sec"],
                    "end_sec": p["end_sec"],
                    "overlap_sec": p["overlap_sec"],
                    "phase_name_zh": p["phase_name_zh"],
                    "description_zh": p["description_zh"],
                }
                for p in matched_preds
            ],
        },
        ensure_ascii=False,
    )

    partial_allowed = {it["item_id"]: (it["partial_0_5"] is not None) for it in flat_items}
    expected_item_ids = {it["item_id"] for it in flat_items}
    expected_rule_ids = {r["rule_id"] for r in rules}

    def validate_judge(parsed: dict[str, Any]) -> dict[str, Any]:
        sc = parsed.get("semantic_coherence")
        if not isinstance(sc, dict):
            raise ValueError("Missing 'semantic_coherence' object")
        alpha_score = float(sc["score"])
        if alpha_score not in {0.0, 0.5, 1.0}:
            raise ValueError(f"semantic_coherence.score must be 0.0, 0.5, or 1.0, got {alpha_score}")
        reason = sc.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("semantic_coherence.reason must be a non-empty string")

        items = parsed.get("items")
        hals = parsed.get("hallucinations")
        if not isinstance(items, list) or not isinstance(hals, list):
            raise ValueError("Missing 'items' or 'hallucinations' list")
        seen_items: set[str] = set()
        for row in items:
            iid = str(row.get("item_id", "")).strip()
            if iid not in expected_item_ids or iid in seen_items:
                raise ValueError(f"Invalid or duplicate item_id: {iid!r}")
            score = float(row["score"])
            if score not in {0.0, 0.5, 1.0}:
                raise ValueError(f"Score for {iid} must be 0.0, 0.5, or 1.0, got {score}")
            if score == 0.5 and not partial_allowed[iid]:
                raise ValueError(f"Item {iid} has partial_0_5=null so score=0.5 is forbidden")
            seen_items.add(iid)
        if seen_items != expected_item_ids:
            raise ValueError(f"Missing items: {sorted(expected_item_ids - seen_items)}")

        seen_rules: set[str] = set()
        for row in hals:
            rid = str(row.get("rule_id", "")).strip()
            if rid not in expected_rule_ids or rid in seen_rules:
                raise ValueError(f"Invalid or duplicate rule_id: {rid!r}")
            if not isinstance(row.get("triggered"), bool):
                raise ValueError(f"Hallucination {rid} 'triggered' must be boolean")
            seen_rules.add(rid)
        if seen_rules != expected_rule_ids:
            raise ValueError(f"Missing hallucination rules: {sorted(expected_rule_ids - seen_rules)}")
        return parsed

    messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_payload},
    ]
    result, usage, is_hit = _load_or_call_cached(
        cache_dir,
        {"task": "judge_phase", "judge_model": judge_model, "messages": messages},
        lambda: client.complete_json(messages, model=judge_model, max_tokens=2048, validator=validate_judge),
    )

    alpha_k = float(result["semantic_coherence"]["score"])
    coherence_reason = str(result["semantic_coherence"]["reason"]).strip()
    item_map = {str(r["item_id"]).strip(): r for r in result["items"]}
    rule_map = {str(r["rule_id"]).strip(): r for r in result["hallucinations"]}

    item_results = [
        {
            "item_id": it["item_id"],
            "slot": it["slot"],
            "score": float(item_map[it["item_id"]]["score"]),
            "evidence": str(item_map[it["item_id"]].get("evidence", "")).strip(),
        }
        for it in flat_items
    ]
    hallucination_results = [
        {
            "rule_id": r["rule_id"],
            "type": r["type"],
            "triggered": bool(rule_map[r["rule_id"]]["triggered"]),
            "evidence": str(rule_map[r["rule_id"]].get("evidence", "")).strip(),
        }
        for r in rules
    ]
    triggered_ids = [h["rule_id"] for h in hallucination_results if h["triggered"]]
    r_k, phase_score = compute_phase_clinical_score(
        c_k, alpha_k, [it["score"] for it in item_results], len(triggered_ids)
    )
    detail = {
        "phase_id": gt_phase["phase_id"],
        "global_seq": gt_phase["global_seq"],
        "video_id": gt_phase["video_id"],
        "raw_phase_name_zh": gt_phase["phase_name_zh"],
        "standard_phase_code": rubric_phase["standard_phase_code"],
        "start_sec": float(gt_phase["local_time"]["start_sec"]),
        "end_sec": float(gt_phase["local_time"]["end_sec"]),
        "coverage_c_k": c_k,
        "coherence_alpha_k": alpha_k,
        "coherence_reason": coherence_reason,
        "raw_recall_r_k": r_k,
        "hallucinations_triggered": triggered_ids,
        "phase_content_score": phase_score,
        "matched_pred_segments": len(matched_preds),
        "item_results": item_results,
        "hallucination_results": hallucination_results,
    }
    u_stat = {
        "prompt_tokens": 0 if is_hit else int(usage.get("prompt_tokens", 0)),
        "completion_tokens": 0 if is_hit else int(usage.get("completion_tokens", 0)),
        "calls": 0 if is_hit else 1,
        "cache_hits": 1 if is_hit else 0,
    }
    return detail, u_stat


def compute_key_event_metrics(
    gt_events: list[dict[str, Any]],
    pred_events: list[dict[str, Any]],
    evaluated_video_ids: set[str],
) -> dict[str, Any] | None:
    """Compute Point-F1@±5s and ±10s when GT key_events are non-empty."""
    gt_filtered = [e for e in gt_events if e.get("video_id") in evaluated_video_ids]
    if not gt_filtered:
        return None
    pred_filtered = [e for e in pred_events if e.get("video_id") in evaluated_video_ids]

    out: dict[str, Any] = {}
    for tol in (5.0, 10.0):
        keys = {(e["video_id"], e["event_type_zh"]) for e in gt_filtered} | {
            (e["video_id"], e.get("event_type_zh", "")) for e in pred_filtered
        }
        tp = fp = fn = 0
        for vid, etype in keys:
            g_ts = [float(e["local_time"]["sec"]) for e in gt_filtered if e["video_id"] == vid and e["event_type_zh"] == etype]
            p_ts = [float(e["sec"]) for e in pred_filtered if e["video_id"] == vid and e.get("event_type_zh") == etype]
            pairs = sorted(
                (abs(pt - gt), pi, gi)
                for pi, pt in enumerate(p_ts)
                for gi, gt in enumerate(g_ts)
                if abs(pt - gt) <= tol + 1e-6
            )
            mp, mg = set(), set()
            for _, pi, gi in pairs:
                if pi not in mp and gi not in mg:
                    mp.add(pi)
                    mg.add(gi)
            tp += len(mp)
            fp += len(p_ts) - len(mp)
            fn += len(g_ts) - len(mg)
        denom = 2 * tp + fp + fn
        out[f"point_f1_{int(tol)}s"] = round((2.0 * tp / denom) if denom > 0 else 0.0, 4)
    return out


def _render_cholect50_summary_markdown(report: dict[str, Any]) -> str:
    """Render human-readable Markdown summary report for CholecT50 mode."""
    tm = report["temporal_metrics"]
    am = report["action_metrics"]
    diag = report["diagnostics"]
    df1 = am["disentangled_f1"]
    hm = am.get("hallucination_metrics")
    conv = am["conversion_stats"]
    hal_str = f"**{report['hallucination_score']:.2f}**" if report.get("hallucination_score") is not None else "N/A (无动作)"

    lines = [
        x for x in [
            f"# Benchmark 评测报告（CholecT50 模式）：{report['case_id']}",
            "",
            f"- **被测模型**：`{report['model_name']}`",
            f"- **裁判/转换模型**：`{report['judge_model']}`",
            f"- **评测范围**：`{report['evaluation_scope']}`",
            (
                f"- **评测划分**：`{report['evaluation_split']}`（共 {len(report['evaluated_videos'])} 台视频）"
                if report.get("evaluation_split")
                else None
            ),
            f"- **动作输入路径**：`{am['action_input_mode']}`"
            + (f"（转换产物：`{am['converted_pred_file']}`）" if am.get("converted_pred_file") else ""),
        ]
        if x is not None
    ]
    lines.extend([
        "",
        "![Benchmark 评测可视化看板](./eval_scores.png)",
        "",
        "## 1. 四维核心得分总览",
        "",
        "| 维度 | 得分 (0–100) | 说明 |",
        "|---|---:|---|",
        f"| **综合总分 (`overall_score`)** | **{report['overall_score']:.2f}** | `0.4 × temporal + 0.6 × action` |",
        f"| **时序分割分 (`temporal_score`)** | **{report['temporal_score']:.2f}** | CholecT50 7 阶段边界、防碎片化与流程顺序 |",
        f"| **细微动作分 (`action_score`)** | **{report['action_score']:.2f}** | 含幻觉惩罚（原始动作分 `action_score_raw={am['action_score_raw']:.2f}`） |",
        f"| **防幻觉安全分 (`hallucination_score`)** | {hal_str} | 确定性三类高危幻觉检测（0 LLM，`100 × (1 - H_rate)`） |",
        "",
        "## 2. 分项指标与诊断",
        "",
        f"- **时序指标**：`Relaxed Macro-F1@±5s = {tm['relaxed_macro_f1_5s']:.4f}` | "
        f"`Segmental F1@25 = {tm['segmental_f1_25']:.4f}` | `EditScore = {tm['edit_score']:.4f}` | "
        f"`Phase mIoU = {tm.get('phase_macro_jaccard', 0.0):.4f}`",
        f"- **动作三元组（0–93 有效集）**：`Macro-F1_IVT = {am['macro_f1_ivt']:.4f}` | "
        f"`Action-Seg-F1@25 = {am['action_seg_f1_25']:.4f}` | "
        f"`Component Mean = {am['component_mean_f1_ivt']:.4f}` | "
        f"`Micro-F1_IVT = {am['micro_f1_ivt']:.4f}`",
        f"- **六维解耦 F1**：`I={df1['I_instrument']:.4f}` | `V={df1['V_verb']:.4f}` | "
        f"`T={df1['T_target']:.4f}` | `IV={df1['IV_pair']:.4f}` | `IT={df1['IT_pair']:.4f}` | "
        f"`IVT={df1['IVT_triplet']:.4f}`",
    ])
    if am.get("map_metrics"):
        mm = am["map_metrics"]
        lines.append(
            f"- **可选 mAP**：`mAP_I={mm['mAP_I']:.4f}` | `mAP_V={mm['mAP_V']:.4f}` | "
            f"`mAP_T={mm['mAP_T']:.4f}` | `mAP_IVT={mm['mAP_IVT']:.4f}`"
        )
    if hm:
        c1, c2, c3 = hm["h_c1_anat_combo"], hm["h_c2_irrev_fab"], hm["h_c3_empty_frame"]
        lines.append(
            f"- **确定性临床高危幻觉**：`H_C1(管道混淆/非法配对)={c1['rate']:.4f} ({c1['count']}/{c1['denom']})` | "
            f"`H_C2(不可逆动作捏造)={c2['rate']:.4f} ({c2['count']}/{c2['denom']})` | "
            f"`H_C3(空/黑屏脑补)={c3['rate']:.4f} ({c3['count']}/{c3['denom']})` | "
            f"`扣分乘子 p_hal={hm['penalty_factor']:.4f}`"
        )
    lines.append(
        f"- **转换与门禁统计**：`in={conv['total_actions_in']}` | `valid_active={conv['valid_active_actions']}` | "
        f"`numeric_direct={conv['numeric_direct_count']}` | `synonym_dict={conv['synonym_dict_hits']}` | "
        f"`llm_unique_terms={conv['llm_mapped_unique_terms']}` | `invalid_combo={conv['invalid_combo_count']}` | "
        f"`dropped={conv['invalid_actions_dropped']}`"
    )
    lines.append(
        f"- **时序工程诊断**：`strict_frame_acc = {diag['strict_frame_acc']:.4f}` | "
        f"`unlabeled_ratio = {diag['unlabeled_ratio']:.4f}` | "
        f"`phase_dropped = {diag['invalid_segments_dropped']}` | "
        f"`phase_trimmed = {diag['overlap_trimmed_count']}`"
    )
    lines.extend([
        "",
        "## 3. 逐视频评分明细",
        "",
        "| Video | 时长 (s) | 时序分 | 动作分 (raw) | 防幻觉安全分 | Macro-F1_IVT | Action-Seg-F1 | 综合分 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for vs in report.get("per_video_summary", []):
        vh_s = f"{vs['hallucination_score']:.2f}" if vs.get("hallucination_score") is not None else "N/A"
        lines.append(
            f"| `{vs['video_id']}` | {vs['duration_sec']:.0f} | {vs['temporal_score']:.2f} | "
            f"{vs['action_score']:.2f} ({vs['action_score_raw']:.2f}) | {vh_s} | "
            f"{vs['macro_f1_ivt']:.4f} | {vs['action_seg_f1_25']:.4f} | **{vs['overall_score']:.2f}** |"
        )
    if report.get("top_triplet_breakdown"):
        lines.extend([
            "",
            "## 4. 高频 / 关键三元组命中明细 (Top 15)",
            "",
            "| ID | `<Instrument, Verb, Target>` | GT 帧数 | Pred 帧数 | Frame F1 | Seg-F1@25 |",
            "|---:|---|---:|---:|---:|---:|",
        ])
        for row in report["top_triplet_breakdown"]:
            lines.append(
                f"| {row['triplet_id']} | `{row['triplet_name']}` | {row['gt_frames']} | "
                f"{row['pred_frames']} | {row['frame_f1']:.4f} | {row['seg_f1_25']:.4f} |"
            )
    lines.append("")
    return "\n".join(lines)


def render_summary_markdown(report: dict[str, Any]) -> str:
    """Render human-readable Markdown summary report (dispatches by benchmark_mode)."""
    if report.get("benchmark_mode") == "cholect50":
        return _render_cholect50_summary_markdown(report)
    tm = report["temporal_metrics"]
    cm = report["clinical_metrics"]
    diag = report["diagnostics"]
    lines = [
        f"# Benchmark 评测报告：{report['case_id']}",
        "",
        f"- **被测模型**：`{report['model_name']}`",
        f"- **裁判模型**：`{report['judge_model']}`",
        f"- **评测范围**：`{report['evaluation_scope']}`",
        "",
        "![Benchmark 评测可视化看板](./eval_scores.png)",
        "",
        "## 1. 核心得分总览",
        "",
        "| 维度 | 得分 (0–100) | 说明 |",
        "|---|---:|---|",
        f"| **综合总分 (`overall_score`)** | **{report['overall_score']:.2f}** | `0.4 × temporal + 0.6 × clinical` |",
        f"| **时序分割分 (`temporal_score`)** | **{report['temporal_score']:.2f}** | 宏观阶段边界、防碎片化与流程顺序 |",
        f"| **临床内容分 (`clinical_score`)** | **{report['clinical_score']:.2f}** | 关系绑定四槽位、语义自洽系数与幻觉红线扣分 |",
        "",
        "## 2. 分项指标与诊断",
        "",
        f"- **时序指标**：`Relaxed Macro-F1@±5s = {tm['relaxed_macro_f1_5s']:.4f}` | "
        f"`Segmental F1@25 = {tm['segmental_f1_25']:.4f}` | `EditScore = {tm['edit_score']:.4f}`",
        f"- **临床四槽位均分（含覆盖率与自洽系数加权）**："
        f"`step_intent={cm['slot_scores']['step_intent']:.3f}` | "
        f"`anatomy={cm['slot_scores']['anatomy']:.3f}` | "
        f"`instruments={cm['slot_scores']['instruments']:.3f}` | "
        f"`actions_findings={cm['slot_scores']['actions_findings']:.3f}`",
        f"- **幻觉、覆盖与自洽**：`hallucination_rate = {cm['hallucination_rate']:.3f}` "
        f"({cm['hallucination_count']} 次) | `mean_coverage_c_k = {cm['mean_coverage_c_k']:.3f}` | "
        f"`mean_coherence_alpha_k = {cm['mean_coherence_alpha_k']:.3f}`",
        f"- **工程诊断**：`strict_frame_acc = {diag['strict_frame_acc']:.4f}` | "
        f"`unlabeled_ratio = {diag['unlabeled_ratio']:.4f}` | "
        f"`invalid_dropped = {diag['invalid_segments_dropped']}` | "
        f"`overlap_trimmed = {diag['overlap_trimmed_count']}`",
        "",
        "## 3. 逐阶段评分明细",
        "",
        "| # | Phase ID | 专家阶段名 | 标准阶段 | 覆盖率 $c_k$ | 自洽 $\\alpha_k$ | 召回 $R_k$ | 幻觉 | 阶段分 |",
        "|---:|---|---|---|---:|---:|---:|---|---:|",
    ]
    for ph in report["per_phase_details"]:
        hals = ",".join(ph["hallucinations_triggered"]) if ph["hallucinations_triggered"] else "无"
        lines.append(
            f"| {ph['global_seq']} | `{ph['phase_id']}` | {ph['raw_phase_name_zh']} | "
            f"`{ph['standard_phase_code']}` | {ph['coverage_c_k']:.3f} | "
            f"{ph['coherence_alpha_k']:.1f} | {ph['raw_recall_r_k']:.3f} | "
            f"{hals} | **{ph['phase_content_score']:.3f}** |"
        )
    lines.append("")
    return "\n".join(lines)


class _LazyClient:
    """Instantiate ChatCompletionClient only when an actual API call is needed."""

    def __init__(self, base_url: str | None = None) -> None:
        self._base_url = base_url
        self._client: ChatCompletionClient | None = None

    def _get(self) -> ChatCompletionClient:
        if self._client is None:
            self._client = ChatCompletionClient(base_url=self._base_url)
        return self._client

    def complete_json(self, *args: Any, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        return self._get().complete_json(*args, **kwargs)


def _evaluate_cholect50_case(
    case_id: str,
    case_dir: Path,
    out_dir: Path,
    gt_case: dict[str, Any],
    pred_case: dict[str, Any],
    taxonomy_cfg: dict[str, Any],
    evaluated_videos: list[str],
    eval_vid_set: set[str],
    eval_scope: str,
    eval_split: str | None,
    judge_model: str,
    base_url: str | None,
    action_mode: str,
    hallucination_lambda: float,
    cholect50_spec_path: Path,
    quiet: bool,
    t_eval_start: float,
) -> dict[str, Any]:
    taxonomy_phases = taxonomy_cfg["phases"]
    mapping_rules_zh = taxonomy_cfg.get("mapping_rules_zh")
    phase_num_to_code = {int(p["phase_id"]): p["code"] for p in taxonomy_phases if "phase_id" in p}
    spec = load_cholect50_spec(cholect50_spec_path)

    videos_by_id = {v["video_id"]: v for v in gt_case["videos"]}
    raw_phases_in = pred_case.get("phases", [])
    raw_actions_in = pred_case.get("actions", [])

    normalized_by_vid, invalid_dropped, overlap_trimmed = normalize_predictions(
        raw_phases_in, videos_by_id, eval_vid_set
    )
    actions_by_vid, action_norm_stats = normalize_action_predictions(
        raw_actions_in, videos_by_id, eval_vid_set, spec, action_mode=action_mode
    )
    kept_segs = sum(len(v) for v in normalized_by_vid.values())
    kept_acts = sum(len(v) for v in actions_by_vid.values())
    log_step(
        1, 5, "双轨合法性门禁清洗 (Dual-Track Validity Gate)",
        f"Phase {len(raw_phases_in)}->{kept_segs} (丢弃{invalid_dropped}/裁重{overlap_trimmed}) | "
        f"Action {len(raw_actions_in)}->{kept_acts} (丢弃{action_norm_stats['invalid_actions_dropped']}, 保留并发重叠)",
        enabled=not quiet,
    )

    log_step(2, 5, "阶段归类 & Action 路径转换", f"action_mode={action_mode}, 模型={judge_model}", enabled=not quiet)
    client: Any = _LazyClient(base_url=base_url)
    cache_dir = out_dir / "judge_cache"
    normalized_by_vid, map_usage = canonicalize_predicted_phases(
        normalized_by_vid,
        gt_case["procedure_name_zh"],
        taxonomy_phases,
        client,
        judge_model,
        cache_dir,
        show_progress=not quiet,
        mapping_rules_zh=mapping_rules_zh,
        phase_num_to_code=phase_num_to_code,
    )
    numeric_actions_by_vid, conv_stats, conv_usage = convert_text_actions_to_numeric(
        actions_by_vid,
        spec,
        client,
        judge_model,
        cache_dir,
        out_dir=out_dir,
        pred_case_meta={
            "case_id": case_id,
            "model_name": pred_case.get("model_name", "unknown"),
            "target_videos": evaluated_videos,
            "phases": [seg for vid in evaluated_videos for seg in normalized_by_vid.get(vid, [])],
        },
    )

    manifest_name = str(gt_case.get("frames_manifest_file", "gt_frames_1hz.jsonl"))
    annotated_frames_by_vid: dict[str, list[dict[str, Any]]] = {v: [] for v in evaluated_videos}
    with (case_dir / manifest_name).open("r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            if row["video_id"] in eval_vid_set and row.get("is_annotated") is True:
                annotated_frames_by_vid[row["video_id"]].append(row)

    gt_phases_by_vid: dict[str, list[dict[str, Any]]] = {v: [] for v in evaluated_videos}
    gt_phases_for_plot: list[dict[str, Any]] = []
    for ph in gt_case["phases"]:
        if ph["video_id"] in eval_vid_set:
            gt_phases_by_vid[ph["video_id"]].append(ph)
            gt_phases_for_plot.append({
                "phase_id": ph["phase_id"],
                "video_id": ph["video_id"],
                "standard_phase_code": ph["standard_phase_code"],
                "start_sec": float(ph["local_time"]["start_sec"]),
                "end_sec": float(ph["local_time"]["end_sec"]),
            })

    # Per-video temporal metrics aggregated by equal-weight mean across evaluated videos
    per_vid_temp: dict[str, dict[str, Any]] = {}
    for vid in evaluated_videos:
        per_vid_temp[vid] = compute_temporal_metrics(
            {vid: gt_phases_by_vid[vid]},
            {vid: normalized_by_vid.get(vid, [])},
            {vid: annotated_frames_by_vid[vid]},
        )

    def _mean(vals: list[float]) -> float:
        return (sum(vals) / len(vals)) if vals else 0.0

    temporal_score = round(_mean([per_vid_temp[v]["temporal_score"] for v in evaluated_videos]), 2)
    temporal_metrics = {
        "relaxed_macro_f1_5s": round(_mean([per_vid_temp[v]["temporal_metrics"]["relaxed_macro_f1_5s"] for v in evaluated_videos]), 4),
        "segmental_f1_25": round(_mean([per_vid_temp[v]["temporal_metrics"]["segmental_f1_25"] for v in evaluated_videos]), 4),
        "edit_score": round(_mean([per_vid_temp[v]["temporal_metrics"]["edit_score"] for v in evaluated_videos]), 4),
        "phase_macro_jaccard": round(_mean([per_vid_temp[v]["temporal_metrics"]["phase_macro_jaccard"] for v in evaluated_videos]), 4),
    }
    strict_frame_acc = round(_mean([per_vid_temp[v]["strict_frame_acc"] for v in evaluated_videos]), 4)
    unlabeled_ratio = round(_mean([per_vid_temp[v]["unlabeled_ratio"] for v in evaluated_videos]), 4)
    pooled_temp = compute_temporal_metrics(gt_phases_by_vid, normalized_by_vid, annotated_frames_by_vid)

    total_frames = sum(len(v) for v in annotated_frames_by_vid.values())
    log_step(
        3, 5, "1 Hz 宏观阶段时序分割计算",
        f"{total_frames} 帧 | S_temporal={temporal_score:.2f} "
        f"(Macro-F1={temporal_metrics['relaxed_macro_f1_5s']:.3f}, Seg-F1={temporal_metrics['segmental_f1_25']:.3f}, "
        f"Edit={temporal_metrics['edit_score']:.3f}, mIoU={temporal_metrics['phase_macro_jaccard']:.3f})",
        enabled=not quiet,
    )

    action_out = compute_cholect50_action_metrics(
        annotated_frames_by_vid,
        numeric_actions_by_vid,
        spec,
        hallucination_lambda=hallucination_lambda,
        has_explicit_confidence=bool(action_norm_stats["has_explicit_confidence"]),
        norm_stats=action_norm_stats,
        conv_stats=conv_stats,
    )
    am = action_out["action_metrics"]
    hm = am.get("hallucination_metrics")
    hal_msg = (
        f"S_hallucination={action_out['hallucination_score']:.2f} (p_hal={hm['penalty_factor']:.3f})"
        if hm is not None else "actions 未提供"
    )
    log_step(
        4, 5, "纯 Python 确定性动作与高危幻觉评分 (0 LLM)",
        f"S_action={action_out['action_score']:.2f} (raw={am['action_score_raw']:.2f}, "
        f"IVT-F1={am['macro_f1_ivt']:.3f}, Seg-F1={am['action_seg_f1_25']:.3f}) | {hal_msg}",
        enabled=not quiet,
    )

    per_video_summary: list[dict[str, Any]] = []
    for vid in evaluated_videos:
        vt = per_vid_temp[vid]["temporal_score"]
        va_info = action_out["per_video_action"][vid]
        v_over = round(0.4 * vt + 0.6 * va_info["action_score"], 2)
        per_video_summary.append({
            "video_id": vid,
            "duration_sec": float(videos_by_id[vid]["duration_sec"]),
            "overall_score": v_over,
            "temporal_score": vt,
            "action_score": va_info["action_score"],
            "action_score_raw": va_info["action_score_raw"],
            "hallucination_score": va_info["hallucination_score"],
            "macro_f1_ivt": va_info["macro_f1_ivt"],
            "action_seg_f1_25": va_info["action_seg_f1_25"],
        })

    overall_score = round(0.4 * temporal_score + 0.6 * action_out["action_score"], 2)
    def _std(vals: list[float]) -> float:
        return round(statistics.pstdev(vals), 2) if len(vals) > 1 else 0.0

    hal_vals = [x["hallucination_score"] for x in per_video_summary if x["hallucination_score"] is not None]
    phase_palette = {
        p["code"]: {
            "color": p.get("color", "#64748B"),
            "label": f"P{p['phase_id']} {p['name_zh']}" if "phase_id" in p else p["name_zh"],
        }
        for p in taxonomy_phases
    }
    run_meta = pred_case.get("run_metadata") or {}
    total_calls = map_usage["calls"] + conv_usage["calls"]
    total_hits = map_usage["cache_hits"] + conv_usage["cache_hits"]
    total_ptok = map_usage["prompt_tokens"] + conv_usage["prompt_tokens"]
    total_ctok = map_usage["completion_tokens"] + conv_usage["completion_tokens"]

    report = {
        "schema_version": "1.1.0",
        "benchmark_mode": "cholect50",
        "case_id": case_id,
        "model_name": pred_case.get("model_name", "unknown"),
        "judge_model": judge_model,
        "evaluation_scope": eval_scope,
        "evaluation_split": eval_split,
        "evaluated_videos": evaluated_videos,
        "overall_score": overall_score,
        "temporal_score": temporal_score,
        "action_score": action_out["action_score"],
        "hallucination_score": action_out["hallucination_score"],
        "clinical_score": None,
        "score_weights": {
            "temporal": 0.4,
            "action": 0.6,
            "hallucination_penalty_lambda": hallucination_lambda,
        },
        "score_std": {
            "overall_score": _std([x["overall_score"] for x in per_video_summary]),
            "temporal_score": _std([x["temporal_score"] for x in per_video_summary]),
            "action_score": _std([x["action_score"] for x in per_video_summary]),
            "hallucination_score": _std(hal_vals) if hal_vals else None,
        },
        "temporal_metrics": temporal_metrics,
        "per_class_relaxed_f1_5s": pooled_temp["per_class_relaxed_f1_5s"],
        "action_metrics": action_out["action_metrics"],
        "phase_palette": phase_palette,
        "diagnostics": {
            "strict_frame_acc": strict_frame_acc,
            "unlabeled_ratio": unlabeled_ratio,
            "invalid_segments_dropped": invalid_dropped,
            "overlap_trimmed_count": overlap_trimmed,
            "invalid_actions_dropped": action_norm_stats["invalid_actions_dropped"],
            "estimated_cost_usd": run_meta.get("estimated_cost_usd"),
            "wall_time_sec": run_meta.get("wall_time_sec"),
            "judge_api_usage": {
                "calls": total_calls,
                "cache_hits": total_hits,
                "prompt_tokens": total_ptok,
                "completion_tokens": total_ctok,
            },
        },
        "gt_phases_for_plot": gt_phases_for_plot,
        "normalized_predicted_phases": [
            seg for vid in evaluated_videos for seg in normalized_by_vid.get(vid, [])
        ],
        "per_video_summary": per_video_summary,
        "top_triplet_breakdown": action_out["top_triplet_breakdown"],
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "eval_report.json"
    summary_path = out_dir / "eval_summary.md"
    chart_path = out_dir / "eval_scores.png"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary_path.write_text(render_summary_markdown(report), encoding="utf-8")
    render_score_chart(report, chart_path)

    eval_elapsed = time.monotonic() - t_eval_start
    hal_disp = f"{action_out['hallucination_score']:.2f}" if action_out["hallucination_score"] is not None else "N/A"
    log_step(
        5, 5, "汇总生成评测报告与可视化看板",
        f"耗时 {eval_elapsed:.2f}s | API 调用 {total_calls} 次, 缓存命中 {total_hits} 次 "
        f"(tokens: in={total_ptok}, out={total_ctok}) | 已写入 {summary_path.name} 与 {chart_path.name}",
        enabled=not quiet,
    )
    print(
        f"[{case_id}] Evaluation complete (cholect50 | {eval_scope}): "
        f"overall={overall_score:.2f} | temporal={temporal_score:.2f} | "
        f"action={action_out['action_score']:.2f} | hallucination={hal_disp} "
        f"-> {report_path} (chart: {chart_path})"
    )
    return report


def evaluate_case(
    case_id: str,
    pred_path: Path,
    out_dir: Path,
    gt_root: Path = DEFAULT_GT_ROOT,
    taxonomy_path: Path = DEFAULT_TAXONOMY_PATH,
    judge_model: str = DEFAULT_MODEL,
    base_url: str | None = None,
    videos_arg: str | None = None,
    split_arg: str | None = None,
    concurrency: int = 4,
    quiet: bool = False,
    mode: str = "auto",
    action_mode: str = "auto",
    hallucination_lambda: float = 0.5,
    cholect50_spec_path: Path = DEFAULT_CHOLECT50_SPEC_PATH,
) -> dict[str, Any]:
    """Run full benchmark evaluation on pred_case.json and emit eval_report.json + eval_summary.md."""
    t_eval_start = time.monotonic()
    case_dir = gt_root / case_id
    gt_case = json.loads((case_dir / "gt_case.json").read_text(encoding="utf-8"))
    taxonomy = json.loads(taxonomy_path.read_text(encoding="utf-8"))
    pred_case = json.loads(pred_path.read_text(encoding="utf-8"))

    if pred_case.get("case_id") and pred_case["case_id"] != case_id:
        raise ValueError(f"pred_case.json case_id {pred_case['case_id']!r} != --case {case_id!r}")

    benchmark_mode = str(gt_case.get("benchmark_mode", "clinical")) if mode == "auto" else mode
    if benchmark_mode not in ("clinical", "cholect50"):
        raise ValueError(f"Unsupported benchmark mode: {benchmark_mode!r}")

    if videos_arg and split_arg:
        raise ValueError("Cannot specify both --videos and --split; choose one.")

    all_video_ids = [v["video_id"] for v in gt_case["videos"]]
    eval_split: str | None = None
    if videos_arg:
        evaluated_videos = [v.strip().upper() for v in videos_arg.split(",") if v.strip()]
    elif split_arg:
        split_norm = split_arg.strip().lower().replace("-", "_")
        if split_norm in ("all", "full"):
            eval_split = "all"
            evaluated_videos = list(all_video_ids)
        elif benchmark_mode != "cholect50":
            raise ValueError(
                f"--split {split_arg!r} is only defined for cholect50 cases; "
                f"use --split all or --videos for {benchmark_mode} cases."
            )
        else:
            spec = load_cholect50_spec(cholect50_spec_path)
            eval_split, evaluated_videos = resolve_cholect50_split(split_arg, all_video_ids, spec)
    elif isinstance(pred_case.get("target_videos"), list) and pred_case["target_videos"]:
        evaluated_videos = [str(v).strip().upper() for v in pred_case["target_videos"]]
    else:
        evaluated_videos = list(all_video_ids)

    unknown_vids = [v for v in evaluated_videos if v not in set(all_video_ids)]
    if unknown_vids:
        raise ValueError(f"Unknown video IDs requested: {unknown_vids}")
    eval_vid_set = set(evaluated_videos)
    if eval_split == "all":
        eval_scope = f"full (split=all, {len(evaluated_videos)}/{len(all_video_ids)} videos)"
    elif eval_split is not None:
        eval_scope = f"split={eval_split} ({len(evaluated_videos)}/{len(all_video_ids)} videos)"
    elif eval_vid_set == set(all_video_ids):
        eval_scope = "full"
    else:
        eval_scope = f"partial ({len(evaluated_videos)}/{len(all_video_ids)} videos: {','.join(evaluated_videos)})"

    log_banner(
        f"Benchmark 评测启动 | mode={benchmark_mode} | case={case_id} | 被测={pred_case.get('model_name', 'unknown')} | 裁判={judge_model} | 范围={eval_scope}",
        enabled=not quiet,
    )

    if benchmark_mode == "cholect50":
        proc_code = str(gt_case.get("procedure_code", "cholect50_cholecystectomy"))
        return _evaluate_cholect50_case(
            case_id=case_id,
            case_dir=case_dir,
            out_dir=out_dir,
            gt_case=gt_case,
            pred_case=pred_case,
            taxonomy_cfg=taxonomy["procedures"][proc_code],
            evaluated_videos=evaluated_videos,
            eval_vid_set=eval_vid_set,
            eval_scope=eval_scope,
            eval_split=eval_split,
            judge_model=judge_model,
            base_url=base_url,
            action_mode=action_mode,
            hallucination_lambda=hallucination_lambda,
            cholect50_spec_path=cholect50_spec_path,
            quiet=quiet,
            t_eval_start=t_eval_start,
        )

    rubric = json.loads((case_dir / "gt_eval_rubric.json").read_text(encoding="utf-8"))
    videos_by_id = {v["video_id"]: v for v in gt_case["videos"]}
    rubric_by_phase_id = {p["phase_id"]: p for p in rubric["phases"]}
    proc_cfg = taxonomy["procedures"][rubric["procedure_code"]]
    taxonomy_phases = proc_cfg["phases"]

    raw_phases_in = pred_case.get("phases", [])
    normalized_by_vid, invalid_dropped, overlap_trimmed = normalize_predictions(
        raw_phases_in, videos_by_id, eval_vid_set
    )
    kept_segs = sum(len(v) for v in normalized_by_vid.values())
    log_step(
        1, 5, "合法性门禁清洗 (Validity Gate)",
        f"原始 {len(raw_phases_in)} 段 -> 保留 {kept_segs} 段 (丢弃 {invalid_dropped}, 裁剪重叠 {overlap_trimmed})",
        enabled=not quiet,
    )

    log_step(2, 5, "自由文本阶段标准化归类", f"使用模型 {judge_model}", enabled=not quiet)
    client = ChatCompletionClient(base_url=base_url)
    cache_dir = out_dir / "judge_cache"
    normalized_by_vid, map_usage = canonicalize_predicted_phases(
        normalized_by_vid,
        gt_case["procedure_name_zh"],
        taxonomy_phases,
        client,
        judge_model,
        cache_dir,
        show_progress=not quiet,
        mapping_rules_zh=proc_cfg.get("mapping_rules_zh"),
    )

    gt_phases_by_vid: dict[str, list[dict[str, Any]]] = {v: [] for v in evaluated_videos}
    eval_gt_phases: list[dict[str, Any]] = []
    for ph in gt_case["phases"]:
        if ph["video_id"] in eval_vid_set:
            enriched = {**ph, "standard_phase_code": rubric_by_phase_id[ph["phase_id"]]["standard_phase_code"]}
            gt_phases_by_vid[ph["video_id"]].append(enriched)
            eval_gt_phases.append(enriched)

    annotated_frames_by_vid: dict[str, list[dict[str, Any]]] = {v: [] for v in evaluated_videos}
    with (case_dir / "gt_frames_5hz.jsonl").open("r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            if row["video_id"] in eval_vid_set and row.get("is_annotated") is True:
                annotated_frames_by_vid[row["video_id"]].append(row)

    total_eval_frames = sum(len(v) for v in annotated_frames_by_vid.values())
    temporal_out = compute_temporal_metrics(gt_phases_by_vid, normalized_by_vid, annotated_frames_by_vid)
    tm_vals = temporal_out["temporal_metrics"]
    log_step(
        3, 5, "5 Hz 帧级确定性时序分割计算",
        f"{total_eval_frames} 有效帧 | S_temporal={temporal_out['temporal_score']:.2f} "
        f"(Macro-F1={tm_vals['relaxed_macro_f1_5s']:.3f}, Seg-F1={tm_vals['segmental_f1_25']:.3f}, Edit={tm_vals['edit_score']:.3f})",
        enabled=not quiet,
    )

    # Module 2: concurrent rubric judging per GT phase
    phase_jobs = []
    for gt_ph in eval_gt_phases:
        r_ph = rubric_by_phase_id[gt_ph["phase_id"]]
        matched, c_k = match_predictions_to_gt_phase(
            float(gt_ph["local_time"]["start_sec"]),
            float(gt_ph["local_time"]["end_sec"]),
            normalized_by_vid.get(gt_ph["video_id"], []),
        )
        phase_jobs.append((gt_ph, r_ph, matched, c_k))

    log_step(
        4, 5, "临床四槽位、语义自洽与幻觉核查",
        f"共 {len(phase_jobs)} 个 GT 阶段 (并发={max(1, concurrency)})",
        enabled=not quiet,
    )

    def _run_phase_job(idx: int, job: tuple[Any, ...]) -> tuple[int, dict[str, Any], dict[str, int], float]:
        t0 = time.monotonic()
        detail, u_stat = _judge_single_phase(*job, client, judge_model, cache_dir)
        return idx, detail, u_stat, time.monotonic() - t0

    results: list[tuple[dict[str, Any], dict[str, int]] | None] = [None] * len(phase_jobs)
    with ProgressBar(total=len(phase_jobs), desc="  临床核查", unit="阶段", enabled=not quiet) as bar:
        if phase_jobs:
            bar.set_status(f"并发核查 {len(phase_jobs)} 个阶段...")
            with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
                futures = [pool.submit(_run_phase_job, idx, job) for idx, job in enumerate(phase_jobs)]
                for fut in as_completed(futures):
                    idx, detail, u_stat, dt = fut.result()
                    results[idx] = (detail, u_stat)
                    if detail["matched_pred_segments"] == 0:
                        tag = "未覆盖"
                    elif u_stat["cache_hits"] > 0:
                        tag = "CACHE"
                    else:
                        tag = f"API {dt:.2f}s"
                    bar.update(
                        1,
                        status=f"{detail['phase_id']} α={detail['coherence_alpha_k']:.1f} 分={detail['phase_content_score']:.3f} ({tag})",
                    )

    per_phase_details = [r[0] for r in results if r is not None]
    judge_usages = [r[1] for r in results if r is not None]

    m_count = len(per_phase_details)
    clinical_score = round(
        100.0 * sum(d["phase_content_score"] for d in per_phase_details) / max(1, m_count), 2
    )
    mean_coverage = round(sum(d["coverage_c_k"] for d in per_phase_details) / max(1, m_count), 4)
    mean_coherence = round(sum(d["coherence_alpha_k"] for d in per_phase_details) / max(1, m_count), 4)
    hal_count = sum(len(d["hallucinations_triggered"]) for d in per_phase_details)
    hal_rate = round(
        sum(1 for d in per_phase_details if d["hallucinations_triggered"]) / max(1, m_count), 4
    )

    slot_scores: dict[str, float] = {}
    for slot_name in ("step_intent", "anatomy", "instruments", "actions_findings"):
        vals = [
            it["score"] * d["coverage_c_k"] * d["coherence_alpha_k"]
            for d in per_phase_details
            for it in d["item_results"]
            if it["slot"] == slot_name
        ]
        slot_scores[slot_name] = round(sum(vals) / len(vals), 4) if vals else 0.0

    key_event_metrics = compute_key_event_metrics(
        gt_case.get("key_events", []), pred_case.get("key_events", []), eval_vid_set
    )

    overall_score = round(0.4 * temporal_out["temporal_score"] + 0.6 * clinical_score, 2)
    run_meta = pred_case.get("run_metadata") or {}

    report = {
        "schema_version": "1.0.0",
        "case_id": case_id,
        "model_name": pred_case.get("model_name", "unknown"),
        "judge_model": judge_model,
        "evaluation_scope": eval_scope,
        "evaluation_split": eval_split,
        "evaluated_videos": evaluated_videos,
        "overall_score": overall_score,
        "temporal_score": temporal_out["temporal_score"],
        "clinical_score": clinical_score,
        "score_weights": {"temporal": 0.4, "clinical": 0.6},
        "temporal_metrics": temporal_out["temporal_metrics"],
        "per_class_relaxed_f1_5s": temporal_out["per_class_relaxed_f1_5s"],
        "clinical_metrics": {
            "slot_scores": slot_scores,
            "hallucination_rate": hal_rate,
            "hallucination_count": hal_count,
            "mean_coverage_c_k": mean_coverage,
            "mean_coherence_alpha_k": mean_coherence,
        },
        "key_event_metrics": key_event_metrics,
        "diagnostics": {
            "strict_frame_acc": temporal_out["strict_frame_acc"],
            "unlabeled_ratio": temporal_out["unlabeled_ratio"],
            "invalid_segments_dropped": invalid_dropped,
            "overlap_trimmed_count": overlap_trimmed,
            "estimated_cost_usd": run_meta.get("estimated_cost_usd"),
            "wall_time_sec": run_meta.get("wall_time_sec"),
            "judge_api_usage": {
                "calls": map_usage["calls"] + sum(u["calls"] for u in judge_usages),
                "cache_hits": map_usage["cache_hits"] + sum(u["cache_hits"] for u in judge_usages),
                "prompt_tokens": map_usage["prompt_tokens"] + sum(u["prompt_tokens"] for u in judge_usages),
                "completion_tokens": map_usage["completion_tokens"] + sum(u["completion_tokens"] for u in judge_usages),
            },
        },
        "normalized_predicted_phases": [
            seg for vid in evaluated_videos for seg in normalized_by_vid.get(vid, [])
        ],
        "per_phase_details": per_phase_details,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "eval_report.json"
    summary_path = out_dir / "eval_summary.md"
    chart_path = out_dir / "eval_scores.png"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary_path.write_text(render_summary_markdown(report), encoding="utf-8")
    render_score_chart(report, chart_path)

    usage_all = report["diagnostics"]["judge_api_usage"]
    eval_elapsed = time.monotonic() - t_eval_start
    log_step(
        5, 5, "汇总生成评测报告与可视化看板",
        f"耗时 {eval_elapsed:.2f}s | API 实时调用 {usage_all['calls']} 次, 缓存命中 {usage_all['cache_hits']} 次 "
        f"(tokens: in={usage_all['prompt_tokens']}, out={usage_all['completion_tokens']}) | "
        f"已写入 {summary_path.name} 与 {chart_path.name}",
        enabled=not quiet,
    )
    print(
        f"[{case_id}] Evaluation complete ({eval_scope}): "
        f"overall={overall_score:.2f} | temporal={temporal_out['temporal_score']:.2f} | "
        f"clinical={clinical_score:.2f} -> {report_path} (chart: {chart_path})"
    )
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Evaluate pred_case.json against benchmark GT.")
    parser.add_argument("--case", required=True, help="Case ID (e.g. case_255)")
    parser.add_argument("--pred", required=True, type=Path, help="Path to pred_case.json")
    parser.add_argument("--out-dir", type=Path, help="Output directory (defaults to pred parent)")
    parser.add_argument("--gt-root", type=Path, default=DEFAULT_GT_ROOT)
    parser.add_argument("--taxonomy", type=Path, default=DEFAULT_TAXONOMY_PATH)
    parser.add_argument("--judge-model", default=DEFAULT_MODEL, help=f"Default {DEFAULT_MODEL}")
    parser.add_argument("--base-url", help="Override OpenAI-compatible /v1 base URL")
    parser.add_argument("--videos", help="Comma-separated video IDs (e.g. VID004)")
    parser.add_argument(
        "--split",
        help="Evaluate standard dataset split: all|full (any mode) or val|validation|test|val_test|train (cholect50)",
    )
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--quiet", action="store_true", help="Suppress step progress output on stderr")
    parser.add_argument(
        "--mode",
        choices=("auto", "clinical", "cholect50"),
        default="auto",
        help="Evaluation mode (auto detects from gt_case.json benchmark_mode)",
    )
    parser.add_argument(
        "--action-mode",
        choices=("auto", "numeric", "text"),
        default="auto",
        help="CholecT50 action input path: numeric (0 LLM) or text (convert 3-field strings first)",
    )
    parser.add_argument(
        "--hallucination-lambda",
        type=float,
        default=0.5,
        help="CholecT50 deterministic hallucination penalty factor lambda (default 0.5)",
    )
    parser.add_argument("--cholect50-spec", type=Path, default=DEFAULT_CHOLECT50_SPEC_PATH)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    pred_path = args.pred.resolve()
    out_dir = (args.out_dir or pred_path.parent).resolve()
    evaluate_case(
        case_id=args.case,
        pred_path=pred_path,
        out_dir=out_dir,
        gt_root=args.gt_root.resolve(),
        taxonomy_path=args.taxonomy.resolve(),
        judge_model=args.judge_model,
        base_url=args.base_url,
        videos_arg=args.videos,
        split_arg=args.split,
        concurrency=args.concurrency,
        quiet=args.quiet,
        mode=args.mode,
        action_mode=args.action_mode,
        hallucination_lambda=args.hallucination_lambda,
        cholect50_spec_path=args.cholect50_spec.resolve(),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
