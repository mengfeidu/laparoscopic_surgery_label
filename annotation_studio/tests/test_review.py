import csv
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from annotation_studio import guided_flow, guided_server, review, server


class Registry:
    cases = {"case_a": {}, "case_b": {}}
    signature = [["synthetic.mp4", 100, 1]]

    def video_signature(self, cid):
        return self.signature

    def get_case_meta(self, cid):
        return {
            "case_id": cid, "display_name": cid, "signature": self.signature,
            "videos": [
                {"video_id": "VID001", "duration_sec": 12.0},
                {"video_id": "VID002", "duration_sec": 8.0},
            ],
        }


def example(cid="case_a"):
    return {
        "case_id": cid, "model_name": "=example",
        "target_videos": ["VID002"],
        "phases": [{"video_id": "VID002", "start_sec": 0.0, "end_sec": 6.0,
                    "phase_name_zh": "示例阶段", "description_zh": "保留原始输出"}],
        "key_events": [{"video_id": "VID002", "sec": 1.0, "event_type_zh": "示例事件"}],
        "actions": [{"video_id": "VID002", "sec": 2.4, "instrument": "钳",
                     "verb": "夹持", "target": "组织"}],
    }


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.registry = Registry()
        self.store = review.ReviewStore(self.registry, self.root / "reviews", "expert_1")

    def test_import_validation_is_atomic(self):
        with self.assertRaisesRegex(ValueError, "未知病例"):
            self.store.create({"predictions": [example(), example("unloaded")]})
        with self.assertRaisesRegex(ValueError, "重复"):
            self.store.create({"predictions": [example(), example()]})
        bad = example()
        bad["phases"][0]["end_sec"] = 9
        with self.assertRaisesRegex(ValueError, "超出分片范围"):
            self.store.create({"predictions": [bad]})
        self.assertEqual(self.store.list(), [])

    def test_scores_exclude_pending_and_unobservable_and_report_omissions(self):
        batch = self.store.create({"predictions": [example(), example("case_b")]})
        items = batch["cases"][0]["items"]
        self.assertEqual(items[2]["start_sec"], 2)
        self.assertEqual(items[2]["end_sec"], 3)
        self.assertIsNone(review.score_batch(batch)[0]["accuracy_pct"])
        for i, verdict in enumerate(("correct", "partial", "unobservable")):
            batch = self.store.update(batch["id"], {"revision": i, "case_id": "case_a",
                                      "action": "decision", "item_id": items[i]["id"],
                                      "verdict": verdict, "note": "示例意见"})
        batch = self.store.update(batch["id"], {"revision": 3, "case_id": "case_a", "action": "omission",
                                  "layer": "L2", "video_id": "VID002", "sec": 3.2, "note": "一条漏标"})
        score = review.score_batch(batch)[0]
        self.assertEqual((score["accuracy_pct"], score["coverage_pct"], score["omissions"]), (50, 50, 1))
        self.assertEqual((score["reviewed"], score["scorable"], score["pending"]), (3, 2, 3))
        self.assertEqual(batch["reviewer_id"], "expert_1")
        self.assertEqual(batch["cases"][0]["items"][0]["prediction"], example()["phases"][0])
        rows = list(csv.DictReader(io.StringIO(review.score_csv(batch).decode("utf-8-sig"))))
        self.assertEqual(len(rows), 12)
        self.assertEqual(rows[4]["model_name"], "'=example")
        self.assertEqual(review.report(batch)["scores"][0], score)

    def test_revision_and_video_binding(self):
        batch = self.store.create({"predictions": [example()]})
        bid = batch["id"]
        data = {"case_id": "case_a", "action": "decision", "revision": 0,
                "item_id": batch["cases"][0]["items"][0]["id"], "verdict": "incorrect"}
        with self.assertRaisesRegex(ValueError, "请填写"):
            self.store.update(bid, data)
        self.store.update(bid, {**data, "note": "目标错误"})
        with self.assertRaises(guided_flow.Conflict):
            self.store.update(bid, data)
        self.registry.signature = []
        with self.assertRaisesRegex(ValueError, "视频已更换"):
            self.store.update(bid, {**data, "revision": 1, "note": "目标错误"})

    def test_numeric_labels_and_storage_isolation(self):
        prediction = example()
        prediction["benchmark_mode"] = "cholect50"
        prediction["phases"] = [dict(video_id="VID002", start_sec=0, end_sec=6, phase_id=1)]
        prediction["actions"] = [dict(video_id="VID002", sec=2, triplet_id=7),
                                 dict(video_id="VID002", sec=3, triplet_id=-1)]
        batch = self.store.create({"predictions": [prediction]})
        items = batch["cases"][0]["items"]
        self.assertEqual(items[0]["label"], "胆囊三角解剖")
        self.assertEqual(items[2]["label"], "grasper · grasp · gallbladder")
        self.assertEqual(items[3]["label"], "无操作")
        second = review.ReviewStore(self.registry, self.root / "other", "expert_2")
        self.assertEqual(second.list(), [])
        restored = review.ReviewStore(self.registry, self.store.root, "expert_1")
        self.assertEqual(restored.read(batch["id"]), batch)
        self.assertFalse((self.root / "case_a.json").exists())

    def test_http_create_review_and_download(self):
        class Guide:
            registry = self.registry
            root = self.root
            annotator_id = "expert_1"

        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), guided_server.make_handler(Guide()))
        self.addCleanup(httpd.server_close)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_port}"

        def post(path, body):
            req = urllib.request.Request(base + path, json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=3) as response:
                return json.load(response)

        with urllib.request.urlopen(base + "/review", timeout=3) as response:
            self.assertIn(b"/static/review.mjs", response.read())
        batch = post("/api/reviews", {"predictions": [example()]})
        path = "/api/reviews/" + batch["id"]
        update = dict(case_id="case_a", revision=0, action="case_note", note="本例整体核对意见")
        saved = post(path, update)
        self.assertEqual(saved["revision"], 1)
        with self.assertRaises(urllib.error.HTTPError) as err:
            post(path, update)
        self.assertEqual(err.exception.code, 409)
        with urllib.request.urlopen(base + path + "/report.json", timeout=3) as response:
            self.assertIn("attachment", response.headers["Content-Disposition"])
            self.assertEqual(json.load(response)["case_notes"]["case_a"]["note"], update["note"])
        with urllib.request.urlopen(base + path + "/scores.csv", timeout=3) as response:
            self.assertIn(b"accuracy_pct,coverage_pct", response.read())
