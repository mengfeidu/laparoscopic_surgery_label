import json
from pathlib import Path
import sys
import tempfile
import unittest

from PIL import Image

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from cholect50_metrics import (
    compute_cholect50_action_metrics,
    convert_text_actions_to_numeric,
    load_cholect50_spec,
    normalize_action_predictions,
    resolve_cholect50_split,
)
from evaluate import evaluate_case
from plot_report import render_score_chart
from run_baseline import _resolve_baseline_videos


class TestCholecT50ActionGateAndScoring(unittest.TestCase):
    def setUp(self) -> None:
        self.spec = load_cholect50_spec()
        self.videos = {"VID99": {"video_id": "VID99", "duration_sec": 20.0}}

    def test_concurrent_gate_preserves_overlap_and_rejects_unstructured_text(self) -> None:
        raw = [
            # Valid concurrent pair at [2, 6): grasper grasp gallbladder + clipper clip cystic_duct
            {"video_id": "VID99", "start_sec": 2.0, "end_sec": 6.0, "instrument_id": 0, "verb_id": 0, "target_id": 0},
            {"video_id": "VID99", "start_sec": 3.0, "end_sec": 5.0, "triplet_id": 79, "confidence": 0.9},
            # Valid 3-field Chinese text
            {"video_id": "VID99", "start_sec": 8.0, "end_sec": 10.0, "instrument": "剪刀", "verb": "剪断", "target": "胆囊管"},
            # Rejected: missing verb (unstructured/incomplete)
            {"video_id": "VID99", "start_sec": 1.0, "end_sec": 3.0, "description_zh": "用剪刀剪断胆囊管"},
            # Rejected: out-of-range instrument_id
            {"video_id": "VID99", "start_sec": 1.0, "end_sec": 3.0, "instrument_id": 99, "verb_id": 0, "target_id": 0},
            # Rejected: time inverted
            {"video_id": "VID99", "start_sec": 5.0, "end_sec": 5.0, "triplet_id": 7},
        ]
        norm, stats = normalize_action_predictions(raw, self.videos, {"VID99"}, self.spec, action_mode="auto")
        self.assertEqual(stats["invalid_actions_dropped"], 3)
        self.assertEqual(stats["numeric_records"], 2)
        self.assertEqual(stats["text_records"], 1)
        self.assertTrue(stats["has_explicit_confidence"])
        self.assertEqual(len(norm["VID99"]), 3)
        # Concurrent intervals [2, 6) and [3, 5) must NOT be trimmed!
        self.assertEqual((norm["VID99"][0]["start_sec"], norm["VID99"][0]["end_sec"]), (2.0, 6.0))
        self.assertEqual((norm["VID99"][1]["start_sec"], norm["VID99"][1]["end_sec"]), (3.0, 5.0))

    def test_numeric_exact_match_and_hallucination_option_a(self) -> None:
        # Build 12s GT timeline:
        # 0-3s empty (-1); 4-7s triplet 7 (grasper,grasp,gallbladder -> I=0,V=0,T=0)
        # 8-11s triplet 79 (clipper,clip,cystic_duct -> I=4,V=4,T=2)
        gt_frames = []
        for s in range(12):
            if s < 4:
                trips = []
            elif s < 8:
                trips = [{"triplet_id": 7, "instrument_id": 0, "verb_id": 0, "target_id": 0}]
            else:
                trips = [{"triplet_id": 79, "instrument_id": 4, "verb_id": 4, "target_id": 2}]
            gt_frames.append({"video_id": "VID99", "sample_idx": s, "local_sec": float(s), "triplets": trips, "is_empty_frame": len(trips) == 0})

        # Case 1: Perfect numeric prediction -> 100.0 action & 100.0 hallucination
        perfect_raw = [
            {"video_id": "VID99", "start_sec": 4.0, "end_sec": 8.0, "triplet_id": 7, "confidence": 0.95},
            {"video_id": "VID99", "start_sec": 8.0, "end_sec": 12.0, "triplet_id": 79, "confidence": 0.90},
        ]
        norm_p, st_p = normalize_action_predictions(perfect_raw, self.videos, {"VID99"}, self.spec, action_mode="numeric")
        res_p = compute_cholect50_action_metrics(
            {"VID99": gt_frames}, norm_p, self.spec,
            has_explicit_confidence=True, norm_stats=st_p,
        )
        self.assertEqual(res_p["action_score"], 100.0)
        self.assertEqual(res_p["hallucination_score"], 100.0)
        self.assertEqual(res_p["action_metrics"]["map_metrics"]["mAP_IVT"], 1.0)

        # Case 2: Risky hallucinations:
        # - At empty frames 0..2s: fabricate scissors cut liver? Wait: empty frame hallucination H_C3 + H_C2 (cut=5 at t=0,1 outside ±5s of clip=4, cut=5 never in GT)
        # - At t=8..10s: swap cystic_duct(2) -> cystic_artery(3) for clipper clip -> H_C1 target confusion!
        bad_raw = [
            {"video_id": "VID99", "start_sec": 0.0, "end_sec": 2.0, "instrument_id": 3, "verb_id": 5, "target_id": 2},
            {"video_id": "VID99", "start_sec": 4.0, "end_sec": 8.0, "triplet_id": 7},
            {"video_id": "VID99", "start_sec": 8.0, "end_sec": 12.0, "instrument_id": 4, "verb_id": 4, "target_id": 3},
        ]
        norm_b, st_b = normalize_action_predictions(bad_raw, self.videos, {"VID99"}, self.spec, action_mode="numeric")
        res_b = compute_cholect50_action_metrics({"VID99": gt_frames}, norm_b, self.spec, norm_stats=st_b)
        hm = res_b["action_metrics"]["hallucination_metrics"]
        self.assertGreater(hm["h_c1_anat_combo"]["count"], 0)
        self.assertEqual(hm["h_c2_irrev_fab"]["count"], 2)  # frames 0, 1 cut=5 outside GT
        self.assertEqual(hm["h_c3_empty_frame"]["count"], 2)  # frames 0, 1 on empty GT
        self.assertLess(res_b["hallucination_score"], 100.0)
        self.assertLess(res_b["action_score"], res_b["action_metrics"]["action_score_raw"])

    def test_text_synonym_conversion_and_roundtrip_consistency(self) -> None:
        gt_frames = [
            {"video_id": "VID99", "sample_idx": s, "local_sec": float(s), "triplets": [{"triplet_id": 79, "instrument_id": 4, "verb_id": 4, "target_id": 2}], "is_empty_frame": False}
            for s in range(6)
        ]
        # 1) valid Chinese 3-field matching triplet 79 (t=0..4), 2) invalid medical combo scissors+clip+cystic_duct (t=4..6)
        text_raw = [
            {"video_id": "VID99", "start_sec": 0.0, "end_sec": 4.0, "instrument": "施夹器", "verb": "夹闭", "target": "胆囊管"},
            {"video_id": "VID99", "start_sec": 4.0, "end_sec": 6.0, "instrument": "剪刀", "verb": "施夹", "target": "胆囊管"},
        ]
        norm_t, st_t = normalize_action_predictions(text_raw, self.videos, {"VID99"}, self.spec, action_mode="text")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            conv_by_vid, conv_stats, usage = convert_text_actions_to_numeric(
                norm_t, self.spec, client=None, judge_model="unused",
                cache_dir=tmp_dir / "cache", out_dir=tmp_dir,
                pred_case_meta={"case_id": "cholect50", "model_name": "test"},
            )
            self.assertEqual(usage["calls"], 0)
            self.assertEqual(conv_stats["synonym_dict_hits"], 2)
            conv_path = tmp_dir / "converted_pred_case.json"
            self.assertTrue(conv_path.is_file())
            res_text = compute_cholect50_action_metrics(
                {"VID99": gt_frames}, conv_by_vid, self.spec, norm_stats=st_t, conv_stats=conv_stats
            )

            # Re-ingest converted_pred_case.json strictly in numeric mode -> must give exact same score!
            conv_json = json.loads(conv_path.read_text(encoding="utf-8"))
            norm_re, st_re = normalize_action_predictions(conv_json["actions"], self.videos, {"VID99"}, self.spec, action_mode="numeric")
            res_num = compute_cholect50_action_metrics({"VID99": gt_frames}, norm_re, self.spec, norm_stats=st_re)
            self.assertEqual(res_text["action_score"], res_num["action_score"])
            self.assertEqual(res_text["hallucination_score"], res_num["hallucination_score"])
            self.assertEqual(res_num["action_metrics"]["conversion_stats"]["invalid_combo_count"], 1)

    def test_end_to_end_cholect50_numeric_zero_llm_and_missing_actions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            case_dir = root / "cholect50"
            case_dir.mkdir(parents=True)
            gt_case = {
                "schema_version": "1.1.0",
                "benchmark_mode": "cholect50",
                "case_id": "cholect50",
                "procedure_code": "cholect50_cholecystectomy",
                "procedure_name_zh": "腹腔镜胆囊切除术",
                "media_type": "frames_only",
                "sampling_hz": 1,
                "frames_manifest_file": "gt_frames_1hz.jsonl",
                "videos": [{"video_id": "VID99", "duration_sec": 6.0}],
                "phases": [
                    {
                        "phase_id": "cholect50_VID99_P01",
                        "global_seq": 1,
                        "video_id": "VID99",
                        "standard_phase_code": "C50_P0_preparation",
                        "phase_name_zh": "术野准备与粘连显露",
                        "local_time": {"start_sec": 0.0, "end_sec": 3.0},
                    },
                    {
                        "phase_id": "cholect50_VID99_P02",
                        "global_seq": 2,
                        "video_id": "VID99",
                        "standard_phase_code": "C50_P2_clipping_and_cutting",
                        "phase_name_zh": "管道夹闭与离断",
                        "local_time": {"start_sec": 3.0, "end_sec": 6.0},
                    },
                ],
                "key_events": [],
            }
            (case_dir / "gt_case.json").write_text(json.dumps(gt_case), encoding="utf-8")
            rows = []
            for s in range(6):
                p_code = "C50_P0_preparation" if s < 3 else "C50_P2_clipping_and_cutting"
                p_id = "cholect50_VID99_P01" if s < 3 else "cholect50_VID99_P02"
                trips = [{"triplet_id": 7, "instrument_id": 0, "verb_id": 0, "target_id": 0}] if s < 3 else [{"triplet_id": 79, "instrument_id": 4, "verb_id": 4, "target_id": 2}]
                rows.append(json.dumps({
                    "video_id": "VID99", "sample_idx": s, "local_sec": float(s),
                    "is_annotated": True, "phase_id": p_id, "standard_phase_code": p_code,
                    "triplets": trips, "is_empty_frame": False,
                }))
            (case_dir / "gt_frames_1hz.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")

            # Test offline numeric evaluation without any API key!
            pred_path = root / "pred.json"
            pred_path.write_text(json.dumps({
                "case_id": "cholect50",
                "model_name": "offline-numeric-model",
                "target_videos": ["VID99"],
                "phases": [
                    {"video_id": "VID99", "start_sec": 0.0, "end_sec": 3.0, "phase_id": 0, "phase_name_zh": "准备", "description_zh": "准备"},
                    {"video_id": "VID99", "start_sec": 3.0, "end_sec": 6.0, "phase_id": 2, "phase_name_zh": "夹闭", "description_zh": "夹闭"},
                ],
                "actions": [
                    {"video_id": "VID99", "start_sec": 0.0, "end_sec": 3.0, "triplet_id": 7},
                    {"video_id": "VID99", "start_sec": 3.0, "end_sec": 6.0, "triplet_id": 79},
                ],
            }), encoding="utf-8")
            out_dir = root / "out"
            rep = evaluate_case(
                case_id="cholect50", pred_path=pred_path, out_dir=out_dir, gt_root=root,
                mode="cholect50", action_mode="numeric", quiet=True,
            )
            self.assertEqual(rep["overall_score"], 100.0)
            self.assertEqual(rep["temporal_score"], 100.0)
            self.assertEqual(rep["action_score"], 100.0)
            self.assertEqual(rep["hallucination_score"], 100.0)
            self.assertEqual(rep["diagnostics"]["judge_api_usage"]["calls"], 0)
            self.assertTrue((out_dir / "eval_scores.png").is_file())
            with Image.open(out_dir / "eval_scores.png") as im:
                self.assertEqual(im.size[0], 1600)

            # Test missing actions fallback -> action_score=0.0, hallucination_score=None
            pred_no_act = root / "pred_no_act.json"
            pred_no_act.write_text(json.dumps({
                "case_id": "cholect50",
                "model_name": "phase-only-model",
                "target_videos": ["VID99"],
                "phases": [
                    {"video_id": "VID99", "start_sec": 0.0, "end_sec": 3.0, "phase_id": 0, "phase_name_zh": "准备", "description_zh": "准备"},
                    {"video_id": "VID99", "start_sec": 3.0, "end_sec": 6.0, "phase_id": 2, "phase_name_zh": "夹闭", "description_zh": "夹闭"},
                ],
            }), encoding="utf-8")
            rep_no = evaluate_case(
                case_id="cholect50", pred_path=pred_no_act, out_dir=root / "out_no", gt_root=root,
                mode="cholect50", quiet=True,
            )
            self.assertEqual(rep_no["temporal_score"], 100.0)
            self.assertEqual(rep_no["action_score"], 0.0)
            self.assertIsNone(rep_no["hallucination_score"])
            self.assertEqual(rep_no["overall_score"], 40.0)

    def test_cholect50_spec_splits_and_aliases(self) -> None:
        splits = self.spec.get("splits", {})
        self.assertEqual(
            splits.get("val"),
            ["VID08", "VID12", "VID29", "VID50", "VID78"],
        )
        self.assertEqual(
            splits.get("test"),
            ["VID06", "VID51", "VID10", "VID73", "VID14", "VID74", "VID32", "VID80", "VID42", "VID111"],
        )
        self.assertEqual(len(splits.get("all", [])), 50)
        self.assertEqual(len(splits.get("train", [])), 35)
        self.assertEqual(len(splits.get("val_test", [])), 15)
        self.assertTrue(set(splits["train"]).isdisjoint(splits["val"]))
        self.assertTrue(set(splits["train"]).isdisjoint(splits["test"]))
        self.assertTrue(set(splits["val"]).isdisjoint(splits["test"]))

        all_vids = splits["all"]
        self.assertEqual(resolve_cholect50_split("validation", all_vids, self.spec), ("val", splits["val"]))
        self.assertEqual(resolve_cholect50_split("test", all_vids, self.spec), ("test", splits["test"]))
        self.assertEqual(resolve_cholect50_split("val+test", all_vids, self.spec), ("val_test", splits["val_test"]))
        self.assertEqual(resolve_cholect50_split("eval", all_vids, self.spec), ("val_test", splits["val_test"]))
        self.assertEqual(resolve_cholect50_split("full", all_vids, self.spec), ("all", all_vids))
        self.assertEqual(resolve_cholect50_split("train", all_vids, self.spec), ("train", splits["train"]))
        with self.assertRaises(ValueError):
            resolve_cholect50_split("unknown_split", all_vids, self.spec)

    def test_evaluate_case_and_baseline_split_selection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            case_dir = root / "cholect50"
            case_dir.mkdir(parents=True)
            vids = ["VID01", "VID08", "VID06"]  # train, val, test
            gt_case = {
                "case_id": "cholect50",
                "benchmark_mode": "cholect50",
                "procedure_code": "cholect50_cholecystectomy",
                "procedure_name_zh": "腹腔镜胆囊切除术",
                "sampling_hz": 1,
                "videos": [
                    {"video_id": vid, "duration_sec": 4.0, "num_frames": 4, "width": 854, "height": 480}
                    for vid in vids
                ],
                "phases": [
                    {
                        "phase_id": f"cholect50_{vid}_P01",
                        "video_id": vid,
                        "global_seq": idx + 1,
                        "standard_phase_code": "C50_P0_preparation",
                        "phase_name_zh": "术野准备与粘连显露",
                        "local_time": {"start_sec": 0.0, "end_sec": 4.0},
                    }
                    for idx, vid in enumerate(vids)
                ],
                "key_events": [],
            }
            (case_dir / "gt_case.json").write_text(json.dumps(gt_case), encoding="utf-8")
            rows = []
            for vid in vids:
                for s in range(4):
                    rows.append(json.dumps({
                        "video_id": vid, "sample_idx": s, "local_sec": float(s),
                        "is_annotated": True,
                        "phase_id": f"cholect50_{vid}_P01",
                        "standard_phase_code": "C50_P0_preparation",
                        "triplets": [{"triplet_id": 7, "instrument_id": 0, "verb_id": 0, "target_id": 0}],
                        "is_empty_frame": False,
                    }))
            (case_dir / "gt_frames_1hz.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")

            # Predictions cover all 3 videos, with VID01 intentionally empty/wrong so split isolation is verified.
            pred_path = root / "pred_multi.json"
            pred_path.write_text(json.dumps({
                "case_id": "cholect50",
                "model_name": "split-test-model",
                "phases": [
                    {"video_id": "VID08", "start_sec": 0.0, "end_sec": 4.0, "phase_id": 0, "phase_name_zh": "准备", "description_zh": "准备"},
                    {"video_id": "VID06", "start_sec": 0.0, "end_sec": 4.0, "phase_id": 0, "phase_name_zh": "准备", "description_zh": "准备"},
                ],
                "actions": [
                    {"video_id": "VID08", "start_sec": 0.0, "end_sec": 4.0, "triplet_id": 7},
                    {"video_id": "VID06", "start_sec": 0.0, "end_sec": 4.0, "triplet_id": 7},
                ],
            }), encoding="utf-8")

            rep_val = evaluate_case(
                case_id="cholect50", pred_path=pred_path, out_dir=root / "out_val", gt_root=root,
                mode="cholect50", action_mode="numeric", split_arg="val", quiet=True,
            )
            self.assertEqual(rep_val["evaluation_split"], "val")
            self.assertEqual(rep_val["evaluated_videos"], ["VID08"])
            self.assertEqual(rep_val["overall_score"], 100.0)

            rep_vt = evaluate_case(
                case_id="cholect50", pred_path=pred_path, out_dir=root / "out_vt", gt_root=root,
                mode="cholect50", action_mode="numeric", split_arg="val_test", quiet=True,
            )
            self.assertEqual(rep_vt["evaluation_split"], "val_test")
            self.assertEqual(rep_vt["evaluated_videos"], ["VID08", "VID06"])
            self.assertEqual(rep_vt["overall_score"], 100.0)

            rep_all = evaluate_case(
                case_id="cholect50", pred_path=pred_path, out_dir=root / "out_all", gt_root=root,
                mode="cholect50", action_mode="numeric", split_arg="all", quiet=True,
            )
            self.assertEqual(rep_all["evaluation_split"], "all")
            self.assertEqual(rep_all["evaluated_videos"], ["VID01", "VID08", "VID06"])
            self.assertLess(rep_all["overall_score"], 100.0)

            with self.assertRaises(ValueError):
                evaluate_case(
                    case_id="cholect50", pred_path=pred_path, out_dir=root / "out_err", gt_root=root,
                    mode="cholect50", videos_arg="VID08", split_arg="val", quiet=True,
                )

            # Baseline resolver uses dataset_index.json + cholect50_spec.json without reading gt_case.json
            (root / "dataset_index.json").write_text(json.dumps({
                "cases": [{
                    "case_id": "cholect50",
                    "benchmark_mode": "cholect50",
                    "sampling_hz": 1,
                    "frames_manifest_file": "cholect50/gt_frames_1hz.jsonl",
                }],
            }), encoding="utf-8")
            base_val, base_split = _resolve_baseline_videos(case_dir, None, "val")
            self.assertEqual(base_split, "val")
            self.assertEqual(base_val, self.spec["splits"]["val"])
            base_vt, base_vt_split = _resolve_baseline_videos(case_dir, None, "val+test")
            self.assertEqual(base_vt_split, "val_test")
            self.assertEqual(base_vt, self.spec["splits"]["val_test"])
            with self.assertRaises(ValueError):
                _resolve_baseline_videos(case_dir, "VID08", "val")

            # Clinical mode: --split test must fail, --split all resolves all clinical videos in baseline
            clin_dir = root / "case_clin"
            clin_dir.mkdir(parents=True)
            (clin_dir / "gt_frames_5hz.jsonl").write_text(
                json.dumps({"video_id": "VID002", "sample_idx": 0, "local_sec": 0.0}) + "\n"
                + json.dumps({"video_id": "VID003", "sample_idx": 0, "local_sec": 0.0}) + "\n",
                encoding="utf-8",
            )
            (clin_dir / "gt_case.json").write_text(json.dumps({
                "case_id": "case_clin",
                "benchmark_mode": "clinical",
                "procedure_code": "lap_cholecystectomy",
                "procedure_name_zh": "腹腔镜胆囊切除术",
                "videos": [{"video_id": "VID002", "duration_sec": 2.0}],
                "phases": [],
            }), encoding="utf-8")
            (root / "dataset_index.json").write_text(json.dumps({
                "cases": [
                    {"case_id": "cholect50", "benchmark_mode": "cholect50", "sampling_hz": 1, "frames_manifest_file": "cholect50/gt_frames_1hz.jsonl"},
                    {"case_id": "case_clin", "benchmark_mode": "clinical", "sampling_hz": 5, "frames_manifest_file": "case_clin/gt_frames_5hz.jsonl"},
                ],
            }), encoding="utf-8")
            self.assertEqual(_resolve_baseline_videos(clin_dir, None, "all"), (["VID002", "VID003"], "all"))
            with self.assertRaises(ValueError):
                _resolve_baseline_videos(clin_dir, None, "test")
            clin_pred = root / "pred_clin.json"
            clin_pred.write_text(json.dumps({"case_id": "case_clin", "model_name": "m", "phases": []}), encoding="utf-8")
            with self.assertRaises(ValueError):
                evaluate_case(
                    case_id="case_clin", pred_path=clin_pred, out_dir=root / "out_clin_err", gt_root=root,
                    mode="clinical", split_arg="test", quiet=True,
                )


if __name__ == "__main__":
    unittest.main()
