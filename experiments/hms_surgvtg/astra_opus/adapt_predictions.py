#!/usr/bin/env python3
"""Losslessly adapt frozen HMS-SurgVTG predictions; never read GT annotations."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import re


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    predictions = json.loads((args.source / "all_predictions.json").read_text())
    queries = json.loads((args.source / "queries.json").read_text())
    old_report = json.loads((args.source / "inference_manifest.json").read_text())
    spec = json.loads(args.spec.read_text())
    categories = spec["categories"]
    triplets = {t["triplet_id"]: t for t in spec["triplets"]}
    query_by_id = {q["id"]: q for q in queries}
    assert len(query_by_id) == len(queries), "Duplicate query IDs"
    assert predictions.keys() == query_by_id.keys(), "Missing or extra predictions"
    canonical_hash = hashlib.sha256(json.dumps(predictions, sort_keys=True).encode()).hexdigest()
    assert canonical_hash == old_report["prediction_sha256"], "Frozen predictions changed"
    videos = sorted({q["video"] for q in queries})
    assert set(videos) == set(spec["splits"]["val_test"]), "Split mismatch"

    phases, actions, instruments = [], [], []
    rebuilt = {qid: [] for qid in query_by_id}
    counts = Counter()
    per_video = defaultdict(Counter)
    for q in queries:
        qid, level, video = q["id"], q["level"], q["video"]
        match = re.fullmatch(r"(VID\d+)_(phase|instrument|triplet)_(\d+)(?:_(\d+))?(?:_(\d+))?", qid)
        assert match and match[1] == video and match[2] == level, qid
        phase_id = int(match[3])
        phase = categories["phase"][str(phase_id)]
        inst_id = int(match[4]) if match[4] is not None else None
        triplet_id = int(match[5]) if match[5] is not None else None
        if level == "phase":
            assert inst_id is None and triplet_id is None, qid
            expected = f"The surgery is in the {phase['en_name']} phase."
        elif level == "instrument":
            assert inst_id is not None and triplet_id is None, qid
            inst = categories["instrument"][str(inst_id)]
            expected = f"During the {phase['en_name']} phase, the {inst} is being used."
            assert q["parent_id"] == f"{video}_phase_{phase_id}", qid
        else:
            assert inst_id is not None and triplet_id is not None, qid
            triplet = triplets[triplet_id]
            assert triplet["instrument_id"] == inst_id, qid
            expected = (f"During the {phase['en_name']} phase, the {triplet['instrument']} "
                        f"is used to {triplet['verb']} the {triplet['target']}.")
            assert q["parent_id"] == f"{video}_instrument_{phase_id}_{inst_id}", qid
        assert q["query"] == expected, f"Vocabulary mismatch: {qid}: {q['query']!r} != {expected!r}"
        expected_split = "val" if video in spec["splits"]["val"] else "test"
        assert q["split"] == expected_split, qid
        segments = predictions[qid]
        counts[level + "_queries"] += 1
        counts[level + "_empty_queries"] += not bool(segments)
        per_video[video][level + "_queries"] += 1
        for i, segment in enumerate(segments):
            assert isinstance(segment, list) and len(segment) == 2, qid
            start, end = segment
            assert all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in segment), qid
            assert 0 <= start < end <= q["duration_sec"], qid
            counts[level + "_segments"] += 1
            per_video[video][level + "_segments"] += 1
            base = {"video_id": video, "start_sec": start, "end_sec": end,
                    "source_query_id": qid, "source_segment_index": i}
            if level == "phase":
                phases.append({**base, "phase_id": phase_id, "standard_phase_code": phase["code"],
                               "phase_name_zh": phase["name_zh"], "description_zh": phase["name_zh"]})
            elif level == "triplet":
                actions.append({**base, "triplet_id": triplet_id})
            else:
                instruments.append({**base, "instrument_id": inst_id, "parent_phase_id": phase_id})

    for row in phases + actions + instruments:
        rebuilt[row["source_query_id"]].append((row["source_segment_index"], [row["start_sec"], row["end_sec"]]))
    rebuilt = {qid: [seg for _, seg in sorted(rows)] for qid, rows in rebuilt.items()}
    assert rebuilt == predictions, "Round-trip changed a prediction interval"
    for rows in [phases, actions, instruments]:
        rows.sort(key=lambda row: (row["video_id"], row["start_sec"], row["end_sec"], row["source_query_id"]))

    caveat = (
        "Rescoring frozen query-conditioned HMS-SurgVTG outputs against the dense CholecT50 benchmark. "
        "Original inference received video-specific phase/instrument/triplet query names and predicted parent intervals. "
        "This is not a new video-only exhaustive annotation run and is not protocol-equivalent to that setting."
    )
    output = {"schema_version": "1.1.0", "benchmark_mode": "cholect50", "case_id": "cholect50",
              "model_name": old_report["model"] + " (HMS query-conditioned, full-timeline image grids)",
              "target_videos": videos, "phases": phases, "actions": actions, "key_events": [],
              "run_metadata": {"original_run": args.source.name, "prediction_source_canonical_sha256": canonical_hash,
                               "conversion_method": "Exact query-ID vocabulary mapping; unchanged half-open intervals",
                               "inference_manifest": old_report,
                               "input_protocol_caveat": caveat}}
    audit = {"status": "passed", "source_run": str(args.source), "source_queries": len(queries),
             "videos": videos, "counts": dict(counts), "per_video": dict(per_video),
             "source_sha256": {name: sha256(args.source / name) for name in ["all_predictions.json", "queries.json", "inference_manifest.json"]},
             "prediction_source_canonical_sha256": canonical_hash,
             "spec_sha256": sha256(args.spec), "all_query_names_match_numeric_vocabulary": True,
             "all_source_intervals_roundtrip_identically": True, "timestamp_convention": "[start_sec, end_sec); no endpoint offset",
             "interval_interpolation_or_gap_filling": False, "confidence_invented": False,
             "ground_truth_annotations_read_by_adapter": False, "input_protocol_caveat": caveat,
             "instrument_layer_note": "Standalone instrument intervals retained separately; the new scorer derives I/V/T from triplet actions.",
             "empty_predictions_note": "Retained in source and audit; emit no new interval for an empty answer."}
    args.out.mkdir(parents=True, exist_ok=True)
    save(args.out / "pred_case.json", output)
    save(args.out / "unscored_instrument_predictions.json", instruments)
    audit["converted_prediction_sha256"] = sha256(args.out / "pred_case.json")
    save(args.out / "conversion_audit.json", audit)
    print(json.dumps({"status": audit["status"], "videos": len(videos), "counts": audit["counts"],
                      "roundtrip_identical": True, "source_canonical_sha256": canonical_hash}, ensure_ascii=False))


if __name__ == "__main__":
    main()
