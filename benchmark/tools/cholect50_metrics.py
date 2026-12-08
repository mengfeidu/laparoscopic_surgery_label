#!/usr/bin/env python3
"""CholecT50 Action-track Validity Gate, text->numeric converter, deterministic IVT & hallucination scorer."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parents[1]
DEFAULT_CHOLECT50_SPEC_PATH = REPO_ROOT / "benchmark" / "schemas" / "cholect50_spec.json"

INVALID_COMBO_PSEUDO_CLASS = "INVALID_COMBO"


def _norm_term(text: str) -> str:
    s = str(text or "").strip().lower()
    s = re.sub(r"[\s_\-]+", " ", s)
    return s.strip()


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


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def load_cholect50_spec(spec_path: Path = DEFAULT_CHOLECT50_SPEC_PATH) -> dict[str, Any]:
    """Load CholecT50 vocabulary, 100 triplet definitions, synonym lookup dicts, and hallucination config."""
    raw = json.loads(spec_path.read_text(encoding="utf-8"))
    cats = raw["categories"]
    triplet_by_id: dict[int, dict[str, Any]] = {}
    ivt_to_tid: dict[tuple[int, int, int], int] = {}
    active_triplet_ids: set[int] = set()
    all_triplet_ids: set[int] = set()

    for row in raw["triplets"]:
        tid = int(row["triplet_id"])
        iid = int(row["instrument_id"])
        vid = int(row["verb_id"])
        tgid = int(row["target_id"])
        triplet_by_id[tid] = dict(row)
        ivt_to_tid[(iid, vid, tgid)] = tid
        all_triplet_ids.add(tid)
        if row.get("is_active", True):
            active_triplet_ids.add(tid)

    inst_syn: dict[str, int] = {}
    verb_syn: dict[str, int] = {}
    target_syn: dict[str, int] = {}

    for k, name in cats["instrument"].items():
        inst_syn[_norm_term(name)] = int(k)
    for k, name in cats["verb"].items():
        verb_syn[_norm_term(name)] = int(k)
    for k, name in cats["target"].items():
        target_syn[_norm_term(name)] = int(k)

    syns = raw.get("synonyms", {})
    for k, idx in syns.get("instrument", {}).items():
        inst_syn[_norm_term(k)] = int(idx)
    for k, idx in syns.get("verb", {}).items():
        verb_syn[_norm_term(k)] = int(idx)
    for k, idx in syns.get("target", {}).items():
        target_syn[_norm_term(k)] = int(idx)

    return {
        "raw": raw,
        "categories": cats,
        "triplet_by_id": triplet_by_id,
        "ivt_to_tid": ivt_to_tid,
        "active_triplet_ids": active_triplet_ids,
        "all_triplet_ids": all_triplet_ids,
        "active_verb_ids": set(int(x) for x in raw.get("active_verb_ids", range(9))),
        "active_target_ids": set(int(x) for x in raw.get("active_target_ids", range(14))),
        "null_verb_id": int(raw.get("null_verb_id", 9)),
        "null_target_id": int(raw.get("null_target_id", 14)),
        "inst_ids": set(int(k) for k in cats["instrument"].keys()),
        "verb_ids": set(int(k) for k in cats["verb"].keys()),
        "target_ids": set(int(k) for k in cats["target"].keys()),
        "inst_syn": inst_syn,
        "verb_syn": verb_syn,
        "target_syn": target_syn,
        "hallucination_config": raw.get("hallucination_config", {}),
        "splits": {str(k): [str(v).upper() for v in vals] for k, vals in raw.get("splits", {}).items()},
    }


SPLIT_ALIASES: dict[str, str] = {
    "all": "all",
    "full": "all",
    "val": "val",
    "validation": "val",
    "valid": "val",
    "test": "test",
    "val_test": "val_test",
    "val+test": "val_test",
    "validation_test": "val_test",
    "validation+test": "val_test",
    "val,test": "val_test",
    "test_val": "val_test",
    "test+val": "val_test",
    "eval": "val_test",
    "train": "train",
}


def resolve_cholect50_split(
    split_name: str,
    all_video_ids: list[str],
    spec: dict[str, Any] | None = None,
) -> tuple[str, list[str]]:
    """Resolve a user split selector (all/val/test/val_test/train) into ordered video IDs."""
    key = split_name.strip().lower().replace("-", "_")
    canonical = SPLIT_ALIASES.get(key)
    if canonical is None:
        raise ValueError(
            f"Unknown split {split_name!r}; expected one of: all, full, val, validation, test, val_test, train"
        )
    if canonical == "all":
        return "all", list(all_video_ids)
    splits = (spec or {}).get("splits") or {}
    if canonical not in splits:
        raise ValueError(f"Split {canonical!r} is not defined in cholect50_spec.json")
    available = set(all_video_ids)
    resolved = [str(v).upper() for v in splits[canonical] if str(v).upper() in available]
    if not resolved:
        raise ValueError(f"No videos from split {canonical!r} matched available dataset videos {all_video_ids}")
    return canonical, resolved


def resolve_numeric_combo(
    i_id: int,
    v_id: int,
    tg_id: int,
    spec: dict[str, Any],
) -> tuple[int | None, str]:
    """Bind (instrument_id, verb_id, target_id) to official triplet_id and combo status."""
    if i_id < 0 or v_id < 0 or tg_id < 0:
        return None, "unmapped"
    tid = spec["ivt_to_tid"].get((i_id, v_id, tg_id))
    if tid is None:
        return None, "invalid_combo"
    if tid in spec["active_triplet_ids"]:
        return tid, "active"
    return tid, "null_triplet"


def normalize_action_predictions(
    raw_actions: list[dict[str, Any]],
    videos_by_id: dict[str, dict[str, Any]],
    evaluated_video_ids: set[str],
    spec: dict[str, Any],
    action_mode: str = "auto",
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Concurrent Action-track Validity Gate (never trims overlapping intervals)."""
    if action_mode not in ("auto", "numeric", "text"):
        raise ValueError(f"Unsupported action_mode: {action_mode!r}")

    invalid_dropped = 0
    numeric_records = 0
    text_records = 0
    has_explicit_confidence = False
    per_vid: dict[str, list[dict[str, Any]]] = {vid: [] for vid in evaluated_video_ids}

    for idx, row in enumerate(raw_actions):
        if not isinstance(row, dict):
            invalid_dropped += 1
            continue
        vid = row.get("video_id")
        if vid not in evaluated_video_ids:
            if vid not in videos_by_id:
                invalid_dropped += 1
            continue

        try:
            if "start_sec" in row and "end_sec" in row:
                s_sec = float(row["start_sec"])
                e_sec = float(row["end_sec"])
            elif "sec" in row:
                sec_val = float(row["sec"])
                if not math.isfinite(sec_val):
                    raise ValueError("Non-finite sec")
                s_sec = float(math.floor(sec_val))
                e_sec = s_sec + 1.0
            else:
                raise ValueError("Missing time fields")
        except (TypeError, ValueError):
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

        conf_raw = row.get("confidence")
        if conf_raw is None:
            conf = 1.0
        else:
            try:
                conf = float(conf_raw)
                if not (math.isfinite(conf) and 0.0 <= conf <= 1.0):
                    raise ValueError("confidence out of [0,1]")
                has_explicit_confidence = True
            except (TypeError, ValueError):
                invalid_dropped += 1
                continue

        has_tid = "triplet_id" in row and row["triplet_id"] is not None
        has_3_ids = (
            "instrument_id" in row and row["instrument_id"] is not None
            and "verb_id" in row and row["verb_id"] is not None
            and "target_id" in row and row["target_id"] is not None
        )
        has_3_texts = (
            isinstance(row.get("instrument"), str) and bool(row["instrument"].strip())
            and isinstance(row.get("verb"), str) and bool(row["verb"].strip())
            and isinstance(row.get("target"), str) and bool(row["target"].strip())
        )

        if has_tid or has_3_ids:
            if has_tid:
                tid_raw = row["triplet_id"]
                if not _is_strict_int(tid_raw):
                    invalid_dropped += 1
                    continue
                if tid_raw == -1:
                    i_id, v_id, tg_id = -1, -1, -1
                    tid_out: int | None = None
                    status = "null_action"
                elif tid_raw in spec["all_triplet_ids"]:
                    t_meta = spec["triplet_by_id"][tid_raw]
                    i_id = int(t_meta["instrument_id"])
                    v_id = int(t_meta["verb_id"])
                    tg_id = int(t_meta["target_id"])
                    tid_out = tid_raw
                    status = "active" if tid_raw in spec["active_triplet_ids"] else "null_triplet"
                else:
                    invalid_dropped += 1
                    continue
            else:
                i_id = row["instrument_id"]
                v_id = row["verb_id"]
                tg_id = row["target_id"]
                if not (_is_strict_int(i_id) and _is_strict_int(v_id) and _is_strict_int(tg_id)):
                    invalid_dropped += 1
                    continue
                if (i_id != -1 and i_id not in spec["inst_ids"]) or (v_id != -1 and v_id not in spec["verb_ids"]) or (tg_id != -1 and tg_id not in spec["target_ids"]):
                    invalid_dropped += 1
                    continue
                tid_out, status = resolve_numeric_combo(i_id, v_id, tg_id, spec)

            if action_mode == "text":
                # If caller insists on text conversion mode and entry also has text, treat as text; otherwise keep numeric.
                if has_3_texts:
                    text_records += 1
                    per_vid[vid].append({
                        "action_idx": idx,
                        "video_id": vid,
                        "start_sec": round(s_clamped, 6),
                        "end_sec": round(e_clamped, 6),
                        "format": "text",
                        "instrument": row["instrument"].strip(),
                        "verb": row["verb"].strip(),
                        "target": row["target"].strip(),
                        "confidence": conf,
                    })
                    continue

            numeric_records += 1
            per_vid[vid].append({
                "action_idx": idx,
                "video_id": vid,
                "start_sec": round(s_clamped, 6),
                "end_sec": round(e_clamped, 6),
                "format": "numeric",
                "instrument_id": i_id,
                "verb_id": v_id,
                "target_id": tg_id,
                "triplet_id": tid_out,
                "combo_status": status,
                "confidence": conf,
                "resolution_source": "numeric_direct",
            })
        elif has_3_texts:
            if action_mode == "numeric":
                invalid_dropped += 1
                continue
            text_records += 1
            per_vid[vid].append({
                "action_idx": idx,
                "video_id": vid,
                "start_sec": round(s_clamped, 6),
                "end_sec": round(e_clamped, 6),
                "format": "text",
                "instrument": row["instrument"].strip(),
                "verb": row["verb"].strip(),
                "target": row["target"].strip(),
                "confidence": conf,
            })
        else:
            invalid_dropped += 1
            continue

    for vid in per_vid:
        per_vid[vid].sort(key=lambda r: (r["start_sec"], r["end_sec"], r["action_idx"]))

    stats = {
        "total_actions_in": len(raw_actions),
        "invalid_actions_dropped": invalid_dropped,
        "numeric_records": numeric_records,
        "text_records": text_records,
        "has_explicit_confidence": has_explicit_confidence,
    }
    return per_vid, stats


def convert_text_actions_to_numeric(
    actions_by_vid: dict[str, list[dict[str, Any]]],
    spec: dict[str, Any],
    client: Any | None,
    judge_model: str,
    cache_dir: Path,
    out_dir: Path | None = None,
    pred_case_meta: dict[str, Any] | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any], dict[str, int]]:
    """Convert Mode-2 structured (instrument, verb, target) text actions to canonical numeric IDs (GT-free)."""
    usage_tot = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0, "cache_hits": 0}
    has_text = any(r["format"] == "text" for segs in actions_by_vid.values() for r in segs)
    if not has_text:
        return actions_by_vid, {
            "numeric_direct_count": sum(len(v) for v in actions_by_vid.values()),
            "synonym_dict_hits": 0,
            "llm_mapped_unique_terms": 0,
            "action_input_mode": "numeric",
            "converted_pred_file": None,
        }, usage_tot

    unmapped_inst: list[str] = []
    unmapped_verb: list[str] = []
    unmapped_target: list[str] = []
    seen_i: set[str] = set()
    seen_v: set[str] = set()
    seen_tg: set[str] = set()

    for segs in actions_by_vid.values():
        for rec in segs:
            if rec["format"] != "text":
                continue
            ni = _norm_term(rec["instrument"])
            nv = _norm_term(rec["verb"])
            nt = _norm_term(rec["target"])
            if ni not in spec["inst_syn"] and ni not in seen_i:
                seen_i.add(ni)
                unmapped_inst.append(rec["instrument"])
            if nv not in spec["verb_syn"] and nv not in seen_v:
                seen_v.add(nv)
                unmapped_verb.append(rec["verb"])
            if nt not in spec["target_syn"] and nt not in seen_tg:
                seen_tg.add(nt)
                unmapped_target.append(rec["target"])

    llm_inst_map: dict[str, int] = {}
    llm_verb_map: dict[str, int] = {}
    llm_target_map: dict[str, int] = {}
    llm_unique_count = len(unmapped_inst) + len(unmapped_verb) + len(unmapped_target)

    if llm_unique_count > 0:
        if client is None:
            raise RuntimeError(
                "Text action terms missed static synonym dictionary and require an API client for Mode-2 conversion."
            )
        cats = spec["categories"]
        sys_prompt = (
            "你是腹腔镜胆囊切除术词表标准化转换器。仅依据给定 CholecT50 枚举词表，"
            "将输入的唯一器械、动作动词和解剖目标短语逐条映射为对应整数 ID（无法明确匹配或语义不符则填 -1，严禁臆测）。\n"
            "输出严格为单个合法 JSON 对象："
            '{"instrument": {"原文": 0}, "verb": {"原文": 2}, "target": {"原文": 0}}'
        )
        user_payload = json.dumps({
            "allowed_instruments": {k: v for k, v in cats["instrument"].items()},
            "allowed_verbs": {k: v for k, v in cats["verb"].items()},
            "allowed_targets": {k: v for k, v in cats["target"].items()},
            "unmapped_instruments": unmapped_inst,
            "unmapped_verbs": unmapped_verb,
            "unmapped_targets": unmapped_target,
        }, ensure_ascii=False)
        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_payload},
        ]

        valid_i = spec["inst_ids"] | {-1}
        valid_v = spec["verb_ids"] | {-1}
        valid_tg = spec["target_ids"] | {-1}

        def validate_conv(parsed: dict[str, Any]) -> dict[str, Any]:
            for field, expected, allowed in (
                ("instrument", unmapped_inst, valid_i),
                ("verb", unmapped_verb, valid_v),
                ("target", unmapped_target, valid_tg),
            ):
                mapping = parsed.get(field)
                if not isinstance(mapping, dict):
                    raise ValueError(f"Missing mapping dict for {field}")
                for term in expected:
                    if term not in mapping:
                        raise ValueError(f"Missing {field} term: {term!r}")
                    val = mapping[term]
                    if not _is_strict_int(val) or val not in allowed:
                        raise ValueError(f"Invalid ID {val!r} for {field} term {term!r}")
            return parsed

        result, usage, is_hit = _load_or_call_cached(
            cache_dir,
            {"task": "convert_cholect50_terms", "judge_model": judge_model, "messages": messages},
            lambda: client.complete_json(messages, model=judge_model, max_tokens=2048, validator=validate_conv),
        )
        if is_hit:
            usage_tot["cache_hits"] += 1
        else:
            usage_tot["calls"] += 1
            usage_tot["prompt_tokens"] += int(usage.get("prompt_tokens", 0))
            usage_tot["completion_tokens"] += int(usage.get("completion_tokens", 0))

        llm_inst_map = {k: int(v) for k, v in result["instrument"].items()}
        llm_verb_map = {k: int(v) for k, v in result["verb"].items()}
        llm_target_map = {k: int(v) for k, v in result["target"].items()}

    numeric_direct = 0
    synonym_hits = 0
    converted_by_vid: dict[str, list[dict[str, Any]]] = {}
    flat_converted_actions: list[dict[str, Any]] = []

    for vid in sorted(actions_by_vid.keys()):
        out_list: list[dict[str, Any]] = []
        for rec in actions_by_vid[vid]:
            if rec["format"] == "numeric":
                numeric_direct += 1
                out_list.append(rec)
                flat_converted_actions.append({
                    "video_id": vid,
                    "start_sec": rec["start_sec"],
                    "end_sec": rec["end_sec"],
                    "instrument_id": rec["instrument_id"],
                    "verb_id": rec["verb_id"],
                    "target_id": rec["target_id"],
                    "triplet_id": rec["triplet_id"],
                    "confidence": rec["confidence"],
                })
                continue

            ni = _norm_term(rec["instrument"])
            nv = _norm_term(rec["verb"])
            nt = _norm_term(rec["target"])
            used_llm = False
            if ni in spec["inst_syn"]:
                i_id = spec["inst_syn"][ni]
            else:
                i_id = llm_inst_map[rec["instrument"]]
                used_llm = True

            if nv in spec["verb_syn"]:
                v_id = spec["verb_syn"][nv]
            else:
                v_id = llm_verb_map[rec["verb"]]
                used_llm = True

            if nt in spec["target_syn"]:
                tg_id = spec["target_syn"][nt]
            else:
                tg_id = llm_target_map[rec["target"]]
                used_llm = True

            if not used_llm:
                synonym_hits += 1

            tid_out, status = resolve_numeric_combo(i_id, v_id, tg_id, spec)
            converted_rec = {
                "action_idx": rec["action_idx"],
                "video_id": vid,
                "start_sec": rec["start_sec"],
                "end_sec": rec["end_sec"],
                "format": "numeric",
                "instrument_id": i_id,
                "verb_id": v_id,
                "target_id": tg_id,
                "triplet_id": tid_out,
                "combo_status": status,
                "confidence": rec["confidence"],
                "resolution_source": "text_llm_mapped" if used_llm else "text_synonym_dict",
                "source_text": {
                    "instrument": rec["instrument"],
                    "verb": rec["verb"],
                    "target": rec["target"],
                },
            }
            out_list.append(converted_rec)
            flat_converted_actions.append({
                "video_id": vid,
                "start_sec": rec["start_sec"],
                "end_sec": rec["end_sec"],
                "instrument_id": i_id,
                "verb_id": v_id,
                "target_id": tg_id,
                "triplet_id": tid_out,
                "confidence": rec["confidence"],
                "source_text": converted_rec["source_text"],
            })
        converted_by_vid[vid] = out_list

    converted_filename: str | None = None
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        converted_path = out_dir / "converted_pred_case.json"
        meta = pred_case_meta or {}
        conv_doc = {
            "schema_version": "1.1.0",
            "benchmark_mode": "cholect50",
            "case_id": meta.get("case_id", "cholect50"),
            "model_name": meta.get("model_name", "unknown"),
            "target_videos": meta.get("target_videos", sorted(actions_by_vid.keys())),
            "conversion_source": "text_to_numeric",
            "phases": meta.get("phases", []),
            "actions": flat_converted_actions,
        }
        converted_path.write_text(json.dumps(conv_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        converted_filename = converted_path.name

    return converted_by_vid, {
        "numeric_direct_count": numeric_direct,
        "synonym_dict_hits": synonym_hits,
        "llm_mapped_unique_terms": llm_unique_count,
        "action_input_mode": "text_converted",
        "converted_pred_file": converted_filename,
    }, usage_tot


def _binary_f1(tp: int, fp: int, fn: int) -> float:
    denom = 2 * tp + fp + fn
    return (2.0 * tp / denom) if denom > 0 else 0.0


def _macro_f1_multilabel(
    gt_sets: list[set[Any]],
    pred_sets: list[set[Any]],
    classes: list[Any],
) -> float:
    if not classes:
        return 0.0
    scores: list[float] = []
    for cls in classes:
        tp = sum(1 for g, p in zip(gt_sets, pred_sets) if cls in g and cls in p)
        fp = sum(1 for g, p in zip(gt_sets, pred_sets) if cls not in g and cls in p)
        fn = sum(1 for g, p in zip(gt_sets, pred_sets) if cls in g and cls not in p)
        scores.append(_binary_f1(tp, fp, fn))
    return sum(scores) / len(scores)


def _extract_class_intervals(frame_sets: list[set[Any]], cls: Any) -> list[tuple[int, int]]:
    intervals: list[tuple[int, int]] = []
    start: int | None = None
    for t, s in enumerate(frame_sets):
        present = cls in s
        if present and start is None:
            start = t
        elif not present and start is not None:
            intervals.append((start, t))
            start = None
    if start is not None:
        intervals.append((start, len(frame_sets)))
    return intervals


def _segment_f1_for_video(
    gt_sets: list[set[Any]],
    pred_sets: list[set[Any]],
    classes: list[Any],
    iou_threshold: float = 0.25,
) -> tuple[float, dict[Any, float]]:
    if not classes:
        return 0.0, {}
    tp_tot = fp_tot = fn_tot = 0
    per_cls_seg_f1: dict[Any, float] = {}
    for cls in classes:
        g_list = _extract_class_intervals(gt_sets, cls)
        p_list = _extract_class_intervals(pred_sets, cls)
        cands: list[tuple[float, int, int]] = []
        for pi, (ps, pe) in enumerate(p_list):
            for gi, (gs, ge) in enumerate(g_list):
                inter = min(pe, ge) - max(ps, gs)
                if inter <= 0:
                    continue
                union = max(pe, ge) - min(ps, gs)
                iou = inter / union
                if iou >= iou_threshold:
                    cands.append((iou, pi, gi))
        cands.sort(key=lambda x: x[0], reverse=True)
        mp: set[int] = set()
        mg: set[int] = set()
        for _, pi, gi in cands:
            if pi not in mp and gi not in mg:
                mp.add(pi)
                mg.add(gi)
        tp = len(mp)
        fp = len(p_list) - tp
        fn = len(g_list) - tp
        tp_tot += tp
        fp_tot += fp
        fn_tot += fn
        per_cls_seg_f1[cls] = _binary_f1(tp, fp, fn)
    return _binary_f1(tp_tot, fp_tot, fn_tot), per_cls_seg_f1


def _average_precision(y_true: list[int], y_score: list[float]) -> float | None:
    """Compute step-wise PR Average Precision following standard detection/ivtmetrics conventions."""
    n_pos = sum(y_true)
    if n_pos == 0:
        return None
    paired = sorted(zip(y_score, y_true), key=lambda x: x[0], reverse=True)
    tp = 0
    fp = 0
    precisions: list[float] = []
    recalls: list[float] = []
    for score, lbl in paired:
        if score <= 0.0 and lbl == 0:
            continue
        if lbl == 1:
            tp += 1
        else:
            fp += 1
        precisions.append(tp / (tp + fp))
        recalls.append(tp / n_pos)
    if tp == 0:
        return 0.0
    # Append recall=0 anchor and make precision monotonically non-increasing from right to left
    mrec = [0.0] + recalls + [recalls[-1]]
    mpre = [0.0] + precisions + [0.0]
    for i in range(len(mpre) - 2, -1, -1):
        mpre[i] = max(mpre[i], mpre[i + 1])
    ap = 0.0
    for i in range(1, len(mrec)):
        if mrec[i] != mrec[i - 1]:
            ap += (mrec[i] - mrec[i - 1]) * mpre[i]
    return ap


def compute_cholect50_action_metrics(
    gt_frames_by_vid: dict[str, list[dict[str, Any]]],
    numeric_actions_by_vid: dict[str, list[dict[str, Any]]],
    spec: dict[str, Any],
    hallucination_lambda: float = 0.5,
    has_explicit_confidence: bool = False,
    norm_stats: dict[str, Any] | None = None,
    conv_stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministic CholecT50 S_action + H_C1/H_C2/H_C3 hallucination scorer."""
    active_tids = spec["active_triplet_ids"]
    active_verbs = spec["active_verb_ids"]
    active_targets = spec["active_target_ids"]
    inst_ids = spec["inst_ids"]
    hal_cfg = spec.get("hallucination_config", {})
    irrev_verbs = set(int(v) for v in hal_cfg.get("irreversible_verb_ids", [4, 5, 8]))
    h_weights = hal_cfg.get("weights", {"h_c1": 0.35, "h_c2": 0.45, "h_c3": 0.20})
    w_c1 = float(h_weights.get("h_c1", 0.35))
    w_c2 = float(h_weights.get("h_c2", 0.45))
    w_c3 = float(h_weights.get("h_c3", 0.20))

    total_actions_after_gate = sum(len(v) for v in numeric_actions_by_vid.values())
    actions_provided = total_actions_after_gate > 0

    valid_active_actions = sum(
        1 for segs in numeric_actions_by_vid.values() for r in segs if r.get("combo_status") == "active"
    )
    invalid_combo_count = sum(
        1 for segs in numeric_actions_by_vid.values() for r in segs if r.get("combo_status") == "invalid_combo"
    )
    unmapped_count = sum(
        1 for segs in numeric_actions_by_vid.values() for r in segs if r.get("combo_status") == "unmapped"
    )

    conv_block = {
        "total_actions_in": int((norm_stats or {}).get("total_actions_in", total_actions_after_gate)),
        "invalid_actions_dropped": int((norm_stats or {}).get("invalid_actions_dropped", 0)),
        "valid_active_actions": valid_active_actions,
        "numeric_direct_count": int((conv_stats or {}).get("numeric_direct_count", (norm_stats or {}).get("numeric_records", 0))),
        "synonym_dict_hits": int((conv_stats or {}).get("synonym_dict_hits", 0)),
        "llm_mapped_unique_terms": int((conv_stats or {}).get("llm_mapped_unique_terms", 0)),
        "invalid_combo_count": invalid_combo_count,
        "unmapped_count": unmapped_count,
    }
    action_input_mode = (conv_stats or {}).get("action_input_mode", "numeric")
    converted_pred_file = (conv_stats or {}).get("converted_pred_file")

    if not actions_provided:
        per_vid_empty = {
            vid: {
                "video_id": vid,
                "action_score": 0.0,
                "action_score_raw": 0.0,
                "hallucination_score": None,
                "macro_f1_ivt": 0.0,
                "action_seg_f1_25": 0.0,
            }
            for vid in sorted(gt_frames_by_vid.keys())
        }
        return {
            "action_score": 0.0,
            "hallucination_score": None,
            "action_metrics": {
                "actions_provided": False,
                "action_input_mode": action_input_mode,
                "converted_pred_file": converted_pred_file,
                "action_score_raw": 0.0,
                "action_score": 0.0,
                "macro_f1_ivt": 0.0,
                "action_seg_f1_25": 0.0,
                "component_mean_f1_ivt": 0.0,
                "disentangled_f1": {
                    "I_instrument": 0.0,
                    "V_verb": 0.0,
                    "T_target": 0.0,
                    "IV_pair": 0.0,
                    "IT_pair": 0.0,
                    "IVT_triplet": 0.0,
                },
                "gt_present_macro_f1_ivt": 0.0,
                "micro_f1_ivt": 0.0,
                "map_metrics": None,
                "hallucination_metrics": None,
                "conversion_stats": conv_block,
            },
            "per_video_action": per_vid_empty,
            "top_triplet_breakdown": [],
        }

    per_vid_action: dict[str, dict[str, Any]] = {}
    vid_macro_ivt: list[float] = []
    vid_gt_macro_ivt: list[float] = []
    vid_micro_ivt: list[float] = []
    vid_seg_f1: list[float] = []
    vid_comp_mean: list[float] = []
    vid_f1_i: list[float] = []
    vid_f1_v: list[float] = []
    vid_f1_t: list[float] = []
    vid_f1_iv: list[float] = []
    vid_f1_it: list[float] = []
    vid_action_raw: list[float] = []
    vid_action_final: list[float] = []
    vid_hal_score: list[float] = []
    vid_map_i: list[float] = []
    vid_map_v: list[float] = []
    vid_map_t: list[float] = []
    vid_map_ivt: list[float] = []

    tot_c1_cnt = tot_c1_den = 0
    tot_c2_cnt = tot_c2_den = 0
    tot_c3_cnt = tot_c3_den = 0

    # Aggregate frame/segment counts per active triplet across all evaluated videos
    global_triplet_stats: dict[int, dict[str, int]] = {}
    global_triplet_seg_f1s: dict[int, list[float]] = {}

    for vid in sorted(gt_frames_by_vid.keys()):
        frames = sorted(gt_frames_by_vid[vid], key=lambda r: int(r["sample_idx"]))
        t_len = len(frames)
        pred_recs = numeric_actions_by_vid.get(vid, [])

        gt_active_sets: list[set[Any]] = []
        gt_i_sets: list[set[int]] = []
        gt_v_sets: list[set[int]] = []
        gt_t_sets: list[set[int]] = []
        gt_iv_sets: list[set[tuple[int, int]]] = []
        gt_it_sets: list[set[tuple[int, int]]] = []
        gt_all_tuples: list[list[tuple[int, int, int]]] = []
        gt_verbs_raw: list[set[int]] = []
        gt_empty_mask: list[bool] = []

        for fr in frames:
            t_set: set[Any] = set()
            i_set: set[int] = set()
            v_set: set[int] = set()
            tg_set: set[int] = set()
            iv_set: set[tuple[int, int]] = set()
            it_set: set[tuple[int, int]] = set()
            raw_tuples: list[tuple[int, int, int]] = []
            raw_verbs: set[int] = set()
            triplets = fr.get("triplets", [])
            for tr in triplets:
                tid = int(tr["triplet_id"])
                ii = int(tr["instrument_id"])
                vv = int(tr["verb_id"])
                tt = int(tr["target_id"])
                raw_tuples.append((ii, vv, tt))
                if vv in active_verbs:
                    raw_verbs.add(vv)
                if tid in active_tids:
                    t_set.add(tid)
                    i_set.add(ii)
                    v_set.add(vv)
                    tg_set.add(tt)
                    iv_set.add((ii, vv))
                    it_set.add((ii, tt))
            gt_active_sets.append(t_set)
            gt_i_sets.append(i_set)
            gt_v_sets.append(v_set)
            gt_t_sets.append(tg_set)
            gt_iv_sets.append(iv_set)
            gt_it_sets.append(it_set)
            gt_all_tuples.append(raw_tuples)
            gt_verbs_raw.append(raw_verbs)
            is_emp = bool(fr.get("is_empty_frame", len(triplets) == 0))
            gt_empty_mask.append(is_emp)

        # Project predictions onto 1 Hz grid
        pred_active_sets: list[set[Any]] = [set() for _ in range(t_len)]
        pred_active_confs: list[dict[int, float]] = [{} for _ in range(t_len)]
        pred_i_sets: list[set[int]] = [set() for _ in range(t_len)]
        pred_i_confs: list[dict[int, float]] = [{} for _ in range(t_len)]
        pred_v_sets: list[set[int]] = [set() for _ in range(t_len)]
        pred_v_confs: list[dict[int, float]] = [{} for _ in range(t_len)]
        pred_t_sets: list[set[int]] = [set() for _ in range(t_len)]
        pred_t_confs: list[dict[int, float]] = [{} for _ in range(t_len)]
        pred_iv_sets: list[set[tuple[int, int]]] = [set() for _ in range(t_len)]
        pred_it_sets: list[set[tuple[int, int]]] = [set() for _ in range(t_len)]
        pred_instances_per_t: list[dict[tuple[int, int, int, str], float]] = [{} for _ in range(t_len)]

        for rec in pred_recs:
            ps = float(rec["start_sec"])
            pe = float(rec["end_sec"])
            conf = float(rec.get("confidence", 1.0))
            i_id = int(rec["instrument_id"])
            v_id = int(rec["verb_id"])
            tg_id = int(rec["target_id"])
            tid = rec.get("triplet_id")
            status = rec["combo_status"]

            for t_idx, fr in enumerate(frames):
                t_sec = float(fr["local_sec"])
                if min(pe, t_sec + 1.0) - max(ps, t_sec) <= 1e-6:
                    continue

                if status in ("active", "invalid_combo"):
                    key = (i_id, v_id, tg_id, status)
                    pred_instances_per_t[t_idx][key] = max(conf, pred_instances_per_t[t_idx].get(key, 0.0))

                if status == "active" and tid is not None:
                    tid_int = int(tid)
                    pred_active_sets[t_idx].add(tid_int)
                    pred_active_confs[t_idx][tid_int] = max(conf, pred_active_confs[t_idx].get(tid_int, 0.0))
                    pred_iv_sets[t_idx].add((i_id, v_id))
                    pred_it_sets[t_idx].add((i_id, tg_id))
                elif status == "invalid_combo":
                    pred_active_sets[t_idx].add(INVALID_COMBO_PSEUDO_CLASS)

                # Component projections (include invalid_combo & partial unmapped valid components)
                if i_id in inst_ids:
                    pred_i_sets[t_idx].add(i_id)
                    pred_i_confs[t_idx][i_id] = max(conf, pred_i_confs[t_idx].get(i_id, 0.0))
                if v_id in active_verbs:
                    pred_v_sets[t_idx].add(v_id)
                    pred_v_confs[t_idx][v_id] = max(conf, pred_v_confs[t_idx].get(v_id, 0.0))
                if tg_id in active_targets:
                    pred_t_sets[t_idx].add(tg_id)
                    pred_t_confs[t_idx][tg_id] = max(conf, pred_t_confs[t_idx].get(tg_id, 0.0))

        gt_union_tids = sorted({c for s in gt_active_sets for c in s})
        pred_union_tids = sorted({c for s in pred_active_sets for c in s}, key=lambda x: (isinstance(x, str), str(x)))
        active_union = gt_union_tids + [c for c in pred_union_tids if c not in set(gt_union_tids)]

        macro_ivt = _macro_f1_multilabel(gt_active_sets, pred_active_sets, active_union)
        gt_present_macro_ivt = _macro_f1_multilabel(gt_active_sets, pred_active_sets, gt_union_tids)
        micro_tp = sum(len(g & p) for g, p in zip(gt_active_sets, pred_active_sets))
        micro_fp = sum(len(p - g) for g, p in zip(gt_active_sets, pred_active_sets))
        micro_fn = sum(len(g - p) for g, p in zip(gt_active_sets, pred_active_sets))
        micro_ivt = _binary_f1(micro_tp, micro_fp, micro_fn)

        seg_f1, per_cls_seg_f1 = _segment_f1_for_video(gt_active_sets, pred_active_sets, active_union, iou_threshold=0.25)

        for tid_int in gt_union_tids:
            if isinstance(tid_int, int):
                tp_t = sum(1 for g, p in zip(gt_active_sets, pred_active_sets) if tid_int in g and tid_int in p)
                fp_t = sum(1 for g, p in zip(gt_active_sets, pred_active_sets) if tid_int not in g and tid_int in p)
                fn_t = sum(1 for g, p in zip(gt_active_sets, pred_active_sets) if tid_int in g and tid_int not in p)
                gf_cnt = sum(1 for g in gt_active_sets if tid_int in g)
                pf_cnt = sum(1 for p in pred_active_sets if tid_int in p)
                st = global_triplet_stats.setdefault(tid_int, {"gt": 0, "pred": 0, "tp": 0, "fp": 0, "fn": 0})
                st["gt"] += gf_cnt
                st["pred"] += pf_cnt
                st["tp"] += tp_t
                st["fp"] += fp_t
                st["fn"] += fn_t
                global_triplet_seg_f1s.setdefault(tid_int, []).append(per_cls_seg_f1.get(tid_int, 0.0))

        u_i = sorted({c for s in gt_i_sets for c in s} | {c for s in pred_i_sets for c in s})
        u_v = sorted({c for s in gt_v_sets for c in s} | {c for s in pred_v_sets for c in s})
        u_t = sorted({c for s in gt_t_sets for c in s} | {c for s in pred_t_sets for c in s})
        u_iv = sorted({c for s in gt_iv_sets for c in s} | {c for s in pred_iv_sets for c in s})
        u_it = sorted({c for s in gt_it_sets for c in s} | {c for s in pred_it_sets for c in s})

        f1_i = _macro_f1_multilabel(gt_i_sets, pred_i_sets, u_i)
        f1_v = _macro_f1_multilabel(gt_v_sets, pred_v_sets, u_v)
        f1_t = _macro_f1_multilabel(gt_t_sets, pred_t_sets, u_t)
        f1_iv = _macro_f1_multilabel(gt_iv_sets, pred_iv_sets, u_iv)
        f1_it = _macro_f1_multilabel(gt_it_sets, pred_it_sets, u_it)
        comp_mean = (f1_i + f1_v + f1_t) / 3.0

        action_score_raw = 100.0 * (0.5 * macro_ivt + 0.3 * seg_f1 + 0.2 * comp_mean)

        # Deterministic Clinical High-Risk Hallucinations (H_C1, H_C2, H_C3)
        c1_cnt = c1_den = 0
        c2_cnt = c2_den = 0
        c3_cnt = c3_den = 0

        for t_idx in range(t_len):
            w_lo = max(0, t_idx - 5)
            w_hi = min(t_len - 1, t_idx + 5)
            win_gt_tuples = [tup for wt in range(w_lo, w_hi + 1) for tup in gt_all_tuples[wt]]
            win_gt_verbs = set().union(*gt_verbs_raw[w_lo : w_hi + 1])

            insts = pred_instances_per_t[t_idx]
            if gt_empty_mask[t_idx]:
                c3_den += 1
                if insts:
                    c3_cnt += 1

            for (i_id, v_id, tg_id, status), _conf in insts.items():
                c1_den += 1
                if status == "invalid_combo":
                    c1_cnt += 1
                elif tg_id in (2, 3):  # cystic_duct (2) vs cystic_artery (3)
                    other_tg = 3 if tg_id == 2 else 2
                    exact_in_win = any(gi == i_id and gv == v_id and gt == tg_id for gi, gv, gt in win_gt_tuples)
                    other_with_same_verb = any(gv == v_id and gt == other_tg for _, gv, gt in win_gt_tuples)
                    if not exact_in_win and other_with_same_verb:
                        c1_cnt += 1

                if v_id in irrev_verbs:
                    c2_den += 1
                    if v_id not in win_gt_verbs:
                        c2_cnt += 1

        tot_c1_cnt += c1_cnt
        tot_c1_den += c1_den
        tot_c2_cnt += c2_cnt
        tot_c2_den += c2_den
        tot_c3_cnt += c3_cnt
        tot_c3_den += c3_den

        r_c1 = (c1_cnt / c1_den) if c1_den > 0 else 0.0
        r_c2 = (c2_cnt / c2_den) if c2_den > 0 else 0.0
        r_c3 = (c3_cnt / c3_den) if c3_den > 0 else 0.0
        h_rate = w_c1 * r_c1 + w_c2 * r_c2 + w_c3 * r_c3
        hal_score = 100.0 * (1.0 - h_rate)
        p_hal = max(0.0, 1.0 - hallucination_lambda * h_rate)
        action_score_final = action_score_raw * p_hal

        vid_macro_ivt.append(macro_ivt)
        vid_gt_macro_ivt.append(gt_present_macro_ivt)
        vid_micro_ivt.append(micro_ivt)
        vid_seg_f1.append(seg_f1)
        vid_comp_mean.append(comp_mean)
        vid_f1_i.append(f1_i)
        vid_f1_v.append(f1_v)
        vid_f1_t.append(f1_t)
        vid_f1_iv.append(f1_iv)
        vid_f1_it.append(f1_it)
        vid_action_raw.append(action_score_raw)
        vid_action_final.append(action_score_final)
        vid_hal_score.append(hal_score)

        if has_explicit_confidence:
            for g_sets, p_confs, cls_list, bucket in (
                (gt_i_sets, pred_i_confs, sorted({c for s in gt_i_sets for c in s}), vid_map_i),
                (gt_v_sets, pred_v_confs, sorted({c for s in gt_v_sets for c in s}), vid_map_v),
                (gt_t_sets, pred_t_confs, sorted({c for s in gt_t_sets for c in s}), vid_map_t),
                (gt_active_sets, pred_active_confs, [c for c in gt_union_tids if isinstance(c, int)], vid_map_ivt),
            ):
                aps = []
                for cls in cls_list:
                    yt = [1 if cls in gs else 0 for gs in g_sets]
                    ys = [pc.get(cls, 0.0) for pc in p_confs]
                    ap = _average_precision(yt, ys)
                    if ap is not None:
                        aps.append(ap)
                bucket.append(sum(aps) / len(aps) if aps else 0.0)

        per_vid_action[vid] = {
            "video_id": vid,
            "action_score": round(action_score_final, 2),
            "action_score_raw": round(action_score_raw, 2),
            "hallucination_score": round(hal_score, 2),
            "macro_f1_ivt": round(macro_ivt, 4),
            "action_seg_f1_25": round(seg_f1, 4),
        }

    def _mean(xs: list[float]) -> float:
        return (sum(xs) / len(xs)) if xs else 0.0

    # Aggregate global hallucination rates consistently
    g_r_c1 = (tot_c1_cnt / tot_c1_den) if tot_c1_den > 0 else 0.0
    g_r_c2 = (tot_c2_cnt / tot_c2_den) if tot_c2_den > 0 else 0.0
    g_r_c3 = (tot_c3_cnt / tot_c3_den) if tot_c3_den > 0 else 0.0
    g_h_rate = w_c1 * g_r_c1 + w_c2 * g_r_c2 + w_c3 * g_r_c3
    g_p_hal = max(0.0, 1.0 - hallucination_lambda * g_h_rate)

    final_action_score = round(_mean(vid_action_final), 2)
    raw_action_score = round(_mean(vid_action_raw), 2)
    mean_hal_score = round(_mean(vid_hal_score), 2)

    map_metrics = None
    if has_explicit_confidence:
        map_metrics = {
            "mAP_I": round(_mean(vid_map_i), 4),
            "mAP_V": round(_mean(vid_map_v), 4),
            "mAP_T": round(_mean(vid_map_t), 4),
            "mAP_IVT": round(_mean(vid_map_ivt), 4),
        }

    top_breakdown = []
    for tid, st in sorted(global_triplet_stats.items(), key=lambda kv: (-kv[1]["gt"], kv[0]))[:15]:
        seg_list = global_triplet_seg_f1s.get(tid, [0.0])
        top_breakdown.append({
            "triplet_id": tid,
            "triplet_name": spec["triplet_by_id"][tid]["name"],
            "gt_frames": st["gt"],
            "pred_frames": st["pred"],
            "frame_f1": round(_binary_f1(st["tp"], st["fp"], st["fn"]), 4),
            "seg_f1_25": round(sum(seg_list) / len(seg_list), 4),
        })

    return {
        "action_score": final_action_score,
        "hallucination_score": mean_hal_score,
        "action_metrics": {
            "actions_provided": True,
            "action_input_mode": action_input_mode,
            "converted_pred_file": converted_pred_file,
            "action_score_raw": raw_action_score,
            "action_score": final_action_score,
            "macro_f1_ivt": round(_mean(vid_macro_ivt), 4),
            "action_seg_f1_25": round(_mean(vid_seg_f1), 4),
            "component_mean_f1_ivt": round(_mean(vid_comp_mean), 4),
            "disentangled_f1": {
                "I_instrument": round(_mean(vid_f1_i), 4),
                "V_verb": round(_mean(vid_f1_v), 4),
                "T_target": round(_mean(vid_f1_t), 4),
                "IV_pair": round(_mean(vid_f1_iv), 4),
                "IT_pair": round(_mean(vid_f1_it), 4),
                "IVT_triplet": round(_mean(vid_macro_ivt), 4),
            },
            "gt_present_macro_f1_ivt": round(_mean(vid_gt_macro_ivt), 4),
            "micro_f1_ivt": round(_mean(vid_micro_ivt), 4),
            "map_metrics": map_metrics,
            "hallucination_metrics": {
                "hallucination_score": mean_hal_score,
                "composite_hallucination_rate": round(g_h_rate, 4),
                "penalty_factor": round(g_p_hal, 4),
                "h_c1_anat_combo": {"count": tot_c1_cnt, "denom": tot_c1_den, "rate": round(g_r_c1, 4)},
                "h_c2_irrev_fab": {"count": tot_c2_cnt, "denom": tot_c2_den, "rate": round(g_r_c2, 4)},
                "h_c3_empty_frame": {"count": tot_c3_cnt, "denom": tot_c3_den, "rate": round(g_r_c3, 4)},
            },
            "conversion_stats": conv_block,
        },
        "per_video_action": per_vid_action,
        "top_triplet_breakdown": top_breakdown,
    }
