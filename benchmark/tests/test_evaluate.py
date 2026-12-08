import io
import sys
import tempfile
from pathlib import Path
import unittest

from PIL import Image

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from api_client import parse_llm_json
from cli_progress import ProgressBar, display_width, truncate_to_width
from plot_report import render_score_chart
from evaluate import (
    compute_phase_clinical_score,
    compute_temporal_metrics,
    match_predictions_to_gt_phase,
    normalize_predictions,
)


class TestApiJsonParser(unittest.TestCase):
    def test_fenced_and_padded_keys(self) -> None:
        raw = '```json\n{"items ": [{"item_id": "S1_1", "score": 1.0}], "hallucinations": []}\n```'
        parsed = parse_llm_json(raw)
        self.assertEqual(parsed["items"][0]["score"], 1.0)
        self.assertEqual(parsed["hallucinations"], [])

    def test_mid_key_newline_repair(self) -> None:
        raw = '{"items\n":[{"item_id":"S1_1","score":0.5,"evidence":"\nok"}],"hallucinations":[]}'
        parsed = parse_llm_json(raw)
        self.assertEqual(parsed["items"][0]["item_id"], "S1_1")
        self.assertEqual(parsed["items"][0]["evidence"], "ok")


class TestValidityGateAndTemporalMetrics(unittest.TestCase):
    def test_normalize_drops_invalid_and_trims_overlap(self) -> None:
        videos = {"VID004": {"video_id": "VID004", "duration_sec": 100.0}}
        raw = [
            {"video_id": "VID004", "start_sec": 10.0, "end_sec": 5.0, "phase_name_zh": "x", "description_zh": "y"},
            {"video_id": "VID004", "start_sec": 0.0, "end_sec": 40.0, "phase_name_zh": "p1", "description_zh": "d1"},
            {"video_id": "VID004", "start_sec": 30.0, "end_sec": 110.0, "phase_name_zh": "p2", "description_zh": "d2"},
        ]
        norm, dropped, trimmed = normalize_predictions(raw, videos, {"VID004"})
        self.assertEqual(dropped, 1)
        self.assertEqual(trimmed, 1)
        segs = norm["VID004"]
        self.assertEqual(len(segs), 2)
        self.assertEqual((segs[0]["start_sec"], segs[0]["end_sec"]), (0.0, 30.0))
        self.assertEqual((segs[1]["start_sec"], segs[1]["end_sec"]), (30.0, 100.0))

    def test_relaxed_buffer_and_unlabeled_penalty(self) -> None:
        # 40 frames at 5Hz (0.0s .. 7.8s? Let's use 0.0s .. 19.8s = 100 frames, transition at 10.0s)
        frames = [
            {"video_id": "VID004", "local_sec": i * 0.2, "phase_id": "P1" if i < 50 else "P2"}
            for i in range(100)
        ]
        gt_phases = {
            "VID004": [
                {"phase_id": "P1", "standard_phase_code": "P4_vessel_duct_transection", "local_time": {"start_sec": 0.0, "end_sec": 10.0}},
                {"phase_id": "P2", "standard_phase_code": "P3_calot_dissection", "local_time": {"start_sec": 10.0, "end_sec": 20.0}},
            ]
        }
        # Prediction switches at 14.0s (4s within ±5s buffer of 10.0s) -> relaxed F1 should be 1.0!
        preds_within_buf = {
            "VID004": [
                {"start_sec": 0.0, "end_sec": 14.0, "standard_phase_code": "P4_vessel_duct_transection"},
                {"start_sec": 14.0, "end_sec": 20.0, "standard_phase_code": "P3_calot_dissection"},
            ]
        }
        out_ok = compute_temporal_metrics(gt_phases, preds_within_buf, {"VID004": frames})
        self.assertEqual(out_ok["temporal_metrics"]["relaxed_macro_f1_5s"], 1.0)
        self.assertEqual(out_ok["temporal_metrics"]["segmental_f1_25"], 1.0)
        self.assertEqual(out_ok["temporal_metrics"]["edit_score"], 1.0)
        self.assertEqual(out_ok["temporal_score"], 100.0)
        self.assertLess(out_ok["strict_frame_acc"], 1.0)

        # Gap [8.0, 12.0) -> UNLABELED even inside ±5s buffer must NOT be forgiven!
        preds_with_gap = {
            "VID004": [
                {"start_sec": 0.0, "end_sec": 8.0, "standard_phase_code": "P4_vessel_duct_transection"},
                {"start_sec": 12.0, "end_sec": 20.0, "standard_phase_code": "P3_calot_dissection"},
            ]
        }
        out_gap = compute_temporal_metrics(gt_phases, preds_with_gap, {"VID004": frames})
        self.assertAlmostEqual(out_gap["unlabeled_ratio"], 0.2, places=3)
        self.assertLess(out_gap["temporal_metrics"]["relaxed_macro_f1_5s"], 1.0)
        self.assertLess(out_gap["temporal_metrics"]["edit_score"], 1.0)


class TestClinicalScoring(unittest.TestCase):
    def test_overlap_filter_and_penalty_math(self) -> None:
        preds = [
            {"start_sec": 0.0, "end_sec": 50.0, "phase_name_zh": "main", "description_zh": "d"},
            # Tiny 1s spill over boundary (<2s and <30% of 20s pred) should be ignored:
            {"start_sec": 59.0, "end_sec": 79.0, "phase_name_zh": "spill", "description_zh": "s"},
        ]
        matched, c_k = match_predictions_to_gt_phase(0.0, 60.0, preds)
        self.assertEqual(len(matched), 1)
        self.assertAlmostEqual(c_k, 50.0 / 60.0, places=4)

        r_k, score = compute_phase_clinical_score(
            c_k, 1.0, [1.0, 0.5, 1.0, 0.5], hallucinations_triggered=1
        )
        self.assertAlmostEqual(r_k, 0.75, places=6)
        # 0.833333 * 1.0 * 0.75 * (1 - 0.3) = 0.4375
        self.assertAlmostEqual(score, 0.4375, places=4)

    def test_semantic_coherence_multiplier_and_veto(self) -> None:
        # Partial coherence (0.5): halves full slot recall score
        r_k_half, score_half = compute_phase_clinical_score(
            1.0, 0.5, [1.0, 1.0, 1.0, 1.0], hallucinations_triggered=0
        )
        self.assertEqual(r_k_half, 1.0)
        self.assertEqual(score_half, 0.5)

        # Coherence veto (0.0): zeroes out phase score even when all slot words matched
        r_k_veto, score_veto = compute_phase_clinical_score(
            1.0, 0.0, [1.0, 1.0, 1.0, 1.0], hallucinations_triggered=0
        )
        self.assertEqual(r_k_veto, 1.0)
        self.assertEqual(score_veto, 0.0)

        with self.assertRaises(ValueError):
            compute_phase_clinical_score(1.0, 0.8, [1.0], hallucinations_triggered=0)


class TestCliProgress(unittest.TestCase):
    def test_cjk_display_width_and_truncation(self) -> None:
        self.assertEqual(display_width("阶段AB"), 6)
        truncated = truncate_to_width("测试中文截断ABCDE", 11)
        self.assertLessEqual(display_width(truncated), 11)
        self.assertTrue(truncated.endswith("..."))

    def test_progress_bar_non_tty_and_tty_modes(self) -> None:
        buf = io.StringIO()
        with ProgressBar(total=3, desc="  测试任务", unit="步", stream=buf) as bar:
            bar.set_status("等待中")
            bar.update(1, status="step1")
            bar.update(2, status="done")
        out = buf.getvalue()
        self.assertIn("(1/3 步", out)
        self.assertIn("100.0% (3/3 步", out)
        self.assertNotIn("\r", out)

        class FakeTTY(io.StringIO):
            def isatty(self) -> bool:
                return True

        tty_buf = FakeTTY()
        with ProgressBar(total=2, desc="  TTY任务", unit="项", stream=tty_buf) as bar:
            bar.set_status("处理中")
            bar.update(2, status="完成")
        tty_out = tty_buf.getvalue()
        self.assertIn("\r\033[K", tty_out)
        self.assertTrue(tty_out.endswith("\n"))


class TestScoreChartRendering(unittest.TestCase):
    def test_render_score_chart_creates_valid_png(self) -> None:
        mock_report = {
            "case_id": "case_255",
            "model_name": "demo-vlm",
            "judge_model": "gemini-4-argon",
            "evaluation_scope": "partial (1/7 videos: VID004)",
            "evaluated_videos": ["VID004"],
            "overall_score": 72.5,
            "temporal_score": 68.0,
            "clinical_score": 75.5,
            "temporal_metrics": {
                "relaxed_macro_f1_5s": 0.72,
                "segmental_f1_25": 0.65,
                "edit_score": 0.625,
            },
            "clinical_metrics": {
                "slot_scores": {
                    "step_intent": 0.85,
                    "anatomy": 0.80,
                    "instruments": 0.75,
                    "actions_findings": 0.70,
                },
                "hallucination_rate": 0.0,
                "hallucination_count": 0,
                "mean_coverage_c_k": 0.96,
                "mean_coherence_alpha_k": 0.9,
            },
            "diagnostics": {
                "strict_frame_acc": 0.69,
                "unlabeled_ratio": 0.01,
                "invalid_segments_dropped": 0,
                "overlap_trimmed_count": 0,
            },
            "normalized_predicted_phases": [
                {"video_id": "VID004", "start_sec": 0.0, "end_sec": 120.0, "standard_phase_code": "P4_vessel_duct_transection"},
                {"video_id": "VID004", "start_sec": 120.0, "end_sec": 240.0, "standard_phase_code": "P5_gallbladder_bed_dissection"},
            ],
            "per_phase_details": [
                {
                    "phase_id": "case_255_VID004_P01",
                    "global_seq": 12,
                    "video_id": "VID004",
                    "raw_phase_name_zh": "暴露胆囊动脉并离断",
                    "standard_phase_code": "P4_vessel_duct_transection",
                    "start_sec": 0.0,
                    "end_sec": 110.0,
                    "coverage_c_k": 1.0,
                    "coherence_alpha_k": 1.0,
                    "raw_recall_r_k": 0.9,
                    "hallucinations_triggered": [],
                    "phase_content_score": 0.9,
                },
                {
                    "phase_id": "case_255_VID004_P02",
                    "global_seq": 13,
                    "video_id": "VID004",
                    "raw_phase_name_zh": "将胆囊顺行切除",
                    "standard_phase_code": "P5_gallbladder_bed_dissection",
                    "start_sec": 110.0,
                    "end_sec": 240.0,
                    "coverage_c_k": 0.92,
                    "coherence_alpha_k": 0.5,
                    "raw_recall_r_k": 0.8,
                    "hallucinations_triggered": [],
                    "phase_content_score": 0.368,
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            out_png = Path(tmp) / "eval_scores.png"
            render_score_chart(mock_report, out_png)
            self.assertTrue(out_png.is_file())
            self.assertGreater(out_png.stat().st_size, 1024)
            with Image.open(out_png) as im:
                self.assertEqual(im.size[0], 1600)
                self.assertGreater(im.size[1], 600)


if __name__ == "__main__":
    unittest.main()
