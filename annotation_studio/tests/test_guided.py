"""Run at the repository root with python -m unittest discover -s annotation_studio/tests."""
import json
from copy import deepcopy
from pathlib import Path
import tempfile
from concurrent.futures import ThreadPoolExecutor
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from annotation_studio import guided_flow as flow, guided_server, server

META = {"case_id": "case_1", "display_name": "示例 1", "total_duration_sec": 60,
        "signature": [["clip.mp4", 100, 1]], "videos": []}
ENTRY = "U_P01_access_exploration"
PEDICLE = "U_P03_vascular_pedicle_control"
LC = "hospital_lc"
DRAIN = "P9_drain_placement"
REPAIR = "U_P05_reconstruction_repair"


def draft(code=ENTRY, preset=None):
    ann = flow.seed(META, preset=preset)
    ann["phases"][0].update(standard_phase_code=code, phase_name_zh="原始名称")
    return ann


def payload(ann, action="save", **values):
    fields = {"phases": ann["phases"]} if ann["guide"]["step"] == "coarse" else {}
    return deepcopy({"case_id": ann["case_id"], "revision": ann["guide"]["revision"],
                     "action": action, "guide": ann["guide"], **fields, **values})


def edit(ann, action="save", **extra):
    return flow.apply_edit(ann, payload(ann, action, **extra), 60)


def fine_request(ann, template="appendectomy"):
    return payload(ann, "fine", position=12.5, token="fine-1", edits={
        "pack_id": template, "phases": ann["phases"], "l0_metadata": ann["l0_metadata"],
        "key_events": [{"id": "e1", "sec": 7.2, "type_id": "clip_applied", "label_zh": "施夹释放",
                        "target_zh": "原目标", "note_zh": "示例"}],
        "l3_focus_windows": [{"id": "f1", "start_sec": 0, "end_sec": 60, "label": "关注窗"}],
        "l3_actions": [
            {"id": "a1", "track": "right_hand", "start_sec": 5, "end_sec": 10,
             "instrument_code": "grasper", "action_code": "grasp", "direct_target_code": "appendix"},
            {"id": "a2", "track": "left_hand", "start_sec": 6, "end_sec": 11},
            {"id": "a3", "track": "uncertain", "start_sec": 20, "end_sec": 22, "result_zh": "遮挡"},
        ],
    })


class GuidanceTests(unittest.TestCase):
    def test_default_is_never_a_preconfirmed_procedure(self):
        for old in (None, server.build_default_annotation(META)):
            ann = flow.seed(META, old)
            self.assertEqual(ann["pack_id"], flow.GENERIC)
            self.assertEqual(ann["guide"]["target_pack_id"], "")
            self.assertFalse(ann["l0_metadata"]["procedure_verified_by_expert"])
            self.assertFalse(ann["l0_metadata"]["procedure_modules"])
            self.assertFalse(ann["l0_metadata"]["procedure_name_zh"])
            self.assertFalse(ann["l0_metadata"]["trocar_layout"])
            self.assertEqual(ann["phases"][0]["review_status"], "flagged")

    def test_verified_previous_data_is_retained(self):
        old = server.build_default_annotation(META)
        old["pack_id"] = LC
        old["l0_metadata"].update(procedure_verified_by_expert=True, procedure_name_zh="已核对名称")
        old["key_events"] = [{"id": "marker_1", "t": 10}]
        old["l3_actions"] = [{"id": "action_1"}]
        old["l3_focus_windows"] = [{"id": "window_1"}]
        ann = flow.seed(META, old)
        self.assertEqual(ann["guide"]["target_pack_id"], LC)
        ann["phases"][0].update(standard_phase_code=ENTRY)
        request = payload(ann, "advance", reviewAcknowledged=True, key_events=[], l3_actions=[])
        review = flow.apply_edit(ann, request, 60)
        result = edit(review, "confirm")
        self.assertEqual(result["phases"], review["phases"])
        self.assertEqual(result["l0_metadata"]["procedure_name_zh"], "已核对名称")
        for key in ("key_events", "l3_actions", "l3_focus_windows"):
            self.assertEqual(result[key], old[key])

    def test_boundaries_and_ids(self):
        phases = draft()["phases"]
        a, b = phases[0], deepcopy(phases[0])
        a["end_sec"] = 20
        b.update(start_sec=20, id="p2")
        flow.validate_phases([a, b], 60)
        for invalid in [{"start_sec": 19.9}, {"start_sec": 20.1}, {"end_sec": 20}, {"end_sec": 59},
                        {"id": a["id"]}, {"end_sec": float("nan")}, {"standard_phase_code": DRAIN}]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                flow.validate_phases([a, {**b, **invalid}], 60)

    def test_incomplete_case_or_skipped_video(self):
        blank = flow.seed(META)
        with self.assertRaisesRegex(ValueError, "尚未选"):
            edit(blank, "advance", reviewAcknowledged=True)
        ann = draft()
        ann["guide"].update(position=60, watched=[[0, 3], [55, 60]])
        with self.assertRaisesRegex(ValueError, "未播放"):
            edit(ann, "advance")
        ann["guide"]["watched"] = [[0, 60]]
        review = edit(ann, "advance")
        self.assertFalse(review["guide"]["watch_confirmed"])
        self.assertFalse(review["l0_metadata"]["procedure_verified_by_expert"])
        with self.assertRaisesRegex(ValueError, "请选择实际术式"):
            edit(review, "confirm")

    def test_one_vocabulary_for_unknown_preset_and_verified_cases(self):
        ui = flow.ui_packs()
        self.assertEqual([key for key, entry in ui.items() if "phases" in entry], [flow.GENERIC])
        self.assertEqual({p["code"] for p in ui[flow.GENERIC]["phases"]}, set(flow.PHASES))
        self.assertNotIn("suggestions", json.dumps(ui))
        for target in flow.PACKS:
            with self.subTest(target=target):
                ann = flow.seed(META, preset=target)
                self.assertEqual(ann["pack_id"], flow.GENERIC)
                self.assertEqual(ann["guide"]["target_pack_id"], target)
                self.assertFalse(ann["l0_metadata"]["procedure_verified_by_expert"])
                payload1 = payload(ann)
                payload1["phases"][0]["standard_phase_code"] = DRAIN
                with self.assertRaisesRegex(ValueError, "通用阶段"):
                    flow.apply_edit(ann, payload1, 60)

    def test_every_procedure_preserves_all_l1_fields(self):
        ann = draft(REPAIR)
        ann["phases"][0].update(end_sec=23.4, note_zh="保留", instruments=["原记录"])
        ann["phases"].append(dict(ann["phases"][0], id="p2", start_sec=23.4, end_sec=60,
                                  standard_phase_code=PEDICLE, phase_name_zh="血管蒂处理"))
        form = edit(ann, "advance", reviewAcknowledged=True)
        for target in flow.PACKS:
            with self.subTest(target=target):
                req = payload(form, "confirm")
                req["guide"].update(target_pack_id=target, custom_name="自定义术式")
                self.assertNotIn("phases", req)
                result = flow.apply_edit(form, req, 60)
                self.assertEqual(result["phases"], ann["phases"])
                self.assertEqual(result["pack_id"], flow.GENERIC)
                self.assertEqual(result["l0_metadata"]["procedure_pack_id"], target)
                self.assertEqual(result["l0_metadata"]["procedure_code"], flow.PACKS[target]["procedure_code"])
                self.assertTrue(result["l0_metadata"]["procedure_verified_by_expert"])
                self.assertNotIn("source_phases", result["guide"])
                self.assertNotIn("choices", result["guide"])

    def test_reconfirm_or_return_does_not_rewrite_l1(self):
        ann = draft(REPAIR)
        form = edit(ann, "advance", reviewAcknowledged=True)
        form["guide"]["target_pack_id"] = "appendectomy"
        for action in ("save", "confirm", "reopen", "save", "confirm", "reopen", "back"):
            if action == "save" and form["l0_metadata"]["procedure_verified_by_expert"]:
                form["guide"]["target_pack_id"] = LC
            form = edit(form, action, phases=[], mapping={"ph_init_1": DRAIN})
            self.assertEqual(form["phases"], ann["phases"])
            self.assertEqual(form["pack_id"], flow.GENERIC)
        self.assertEqual(form["l0_metadata"]["procedure_pack_id"], LC)
        self.assertEqual(form["guide"]["step"], "coarse")

    def test_pending_and_custom_procedure_remain_independent(self):
        ann = flow.seed(META)
        ann["phases"][0]["rough_pending"] = True
        form = edit(ann, "advance", reviewAcknowledged=True)
        form["guide"].update(deferred=True)
        saved = edit(form)
        self.assertTrue(saved["guide"]["deferred"])
        saved["guide"].update(target_pack_id=flow.GENERIC)
        with self.assertRaisesRegex(ValueError, "填写"):
            edit(saved, "confirm")
        saved["guide"].update(custom_name="测试术式", module_text="甲、乙，甲")
        confirmed = edit(saved, "confirm")
        self.assertEqual(confirmed["l0_metadata"]["procedure_modules"], ["甲", "乙"])
        self.assertEqual(confirmed["l0_metadata"]["procedure_name_zh"], "测试术式")
        self.assertFalse(confirmed["guide"]["deferred"])
        self.assertEqual(confirmed["phases"], ann["phases"])

    def test_archived_l1_is_restored_on_version_upgrade(self):
        old = draft(REPAIR)
        original = deepcopy(old["phases"])
        old["guide"].update(version=1, step="done", source_pack_id=flow.GENERIC, target_pack_id=LC,
                            source_phases=original, choices={"ph_init_1": DRAIN})
        old["pack_id"] = LC
        old["phases"][0].update(standard_phase_code=DRAIN, phase_name_zh="旧流程写入的阶段")
        old["l0_metadata"].update(procedure_verified_by_expert=True, procedure_name_zh="已选术式")
        updated = flow.migrate(old, 60)
        self.assertEqual(updated["phases"], original)
        self.assertEqual(updated["l0_metadata"]["procedure_pack_id"], LC)
        self.assertEqual(updated["l0_metadata"]["procedure_name_zh"], "已选术式")
        self.assertEqual(updated["guide"]["step"], "done")
        self.assertEqual(flow.migrate(updated, 60), updated)
        self.assertEqual(old["phases"][0]["standard_phase_code"], DRAIN)
        self.assertEqual(edit(updated, "reopen")["phases"], original)

    def test_legacy_code_only_passes_through_on_its_original_segment(self):
        old = server.build_default_annotation(META)
        old["pack_id"] = LC
        old["phases"][0].update(standard_phase_code=DRAIN, phase_name_zh="已录入的旧标签")
        ann = flow.seed(META, old)
        self.assertEqual(ann["pack_id"], flow.GENERIC)
        self.assertEqual(edit(ann)["phases"], old["phases"])
        new = deepcopy(ann["phases"])
        new[0]["id"] = "new_id"
        with self.assertRaisesRegex(ValueError, "通用阶段"):
            edit(ann, phases=new)

    def test_special_phases_preserved_on_completion(self):
        for code in flow.OUTSIDE, flow.OTHER:
            form = edit(draft(code, LC), "advance", reviewAcknowledged=True)
            self.assertEqual(edit(form, "confirm")["phases"], form["phases"])

    def test_reject_wrong_id_revision_and_ignore_procedure_while_coarse(self):
        ann = draft()
        with self.assertRaises(ValueError):
            edit(ann, case_id="other")
        with self.assertRaises(flow.Conflict):
            edit(ann, revision=7)
        data = payload(ann)
        data["guide"]["target_pack_id"] = LC
        self.assertEqual(flow.apply_edit(ann, data, 60)["guide"]["target_pack_id"], "")
        data["guide"]["version"] = 1
        with self.assertRaises(flow.Conflict):
            flow.apply_edit(ann, data, 60)
        self.assertEqual(ann["guide"]["revision"], 0)


class FineFlowTests(unittest.TestCase):
    def setUp(self):
        self.coarse = draft(REPAIR)
        self.form = edit(self.coarse, "advance", reviewAcknowledged=True)
        self.form["guide"]["target_pack_id"] = "appendectomy"
        self.confirmed = edit(self.form, "confirm")

    def test_fine_requires_this_case_and_a_confirmed_procedure(self):
        for ann in (self.coarse, self.form):
            with self.assertRaises(ValueError):
                flow.apply_edit(ann, fine_request(ann), 60)
        req = fine_request(self.confirmed)
        req["case_id"] = "case_2"
        with self.assertRaises(ValueError):
            flow.apply_edit(self.confirmed, req, 60)

    def test_fine_template_and_reconfirmation_are_independent_of_l1(self):
        ann = self.confirmed
        req = fine_request(ann, LC)
        saved = flow.apply_edit(ann, req, 60)
        self.assertEqual(saved["pack_id"], flow.GENERIC)
        self.assertEqual(saved["guide"]["fine_pack_id"], LC)
        self.assertEqual(saved["l0_metadata"], ann["l0_metadata"])
        self.assertEqual(saved["guide"]["fine_position"], 12.5)
        self.assertEqual(saved["guide"]["position"], ann["guide"]["position"])
        self.assertEqual(saved["guide"]["last_token"], "fine-1")
        with self.assertRaises(flow.Conflict):
            flow.apply_edit(saved, req, 60)
        form = edit(saved, "reopen")
        form["guide"]["target_pack_id"] = "hernia_repair"
        reconfirmed = edit(form, "confirm")
        self.assertEqual(reconfirmed["guide"]["fine_pack_id"], "hernia_repair")
        coarse = edit(reconfirmed, "edit_coarse")
        self.assertEqual(coarse["guide"]["step"], "coarse")
        for record in [saved, reconfirmed, coarse, edit(edit(coarse, "advance"), "confirm")]:
            self.assertEqual(record["phases"], self.coarse["phases"])
            for key in ("key_events", "l3_actions", "l3_focus_windows"):
                self.assertEqual(record[key], req["edits"][key])

    def test_invalid_fine_edits_never_overwrite_the_case(self):
        before = deepcopy(self.confirmed)
        for key, patch_data in [
            ("l3_focus_windows", {"end_sec": 0}), ("key_events", {"sec": -1}),
            ("l3_actions", {"end_sec": 70}), ("l3_actions", {"start_sec": float("nan")}),
            ("phases", {"standard_phase_code": DRAIN}),
        ]:
            with self.subTest(key=key, invalid=patch_data):
                req = fine_request(self.confirmed)
                req["edits"][key][0].update(patch_data)
                with self.assertRaises(ValueError):
                    flow.apply_edit(self.confirmed, req, 60)
                self.assertEqual(self.confirmed, before)

    def test_explicit_full_editor_metadata_and_phase_changes_round_trip(self):
        req = fine_request(self.confirmed)
        req["edits"]["l0_metadata"].update(annotator_name="示例", procedure_pack_id=LC,
                                            procedure_modules=["操作甲", "操作乙"])
        req["edits"]["phases"][0]["clinical_pearl_zh"] = "保留说明"
        saved = flow.apply_edit(self.confirmed, req, 60)
        self.assertEqual(saved["l0_metadata"]["procedure_pack_id"], "appendectomy")
        self.assertEqual(saved["l0_metadata"]["annotator_name"], "示例")
        self.assertEqual(saved["guide"]["module_text"], "操作甲、操作乙")
        self.assertEqual(saved["phases"][0]["clinical_pearl_zh"], "保留说明")


class Registry:
    cases = {"case_1": META}

    def get_case_meta(self, cid):
        return META


class StorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.original = self.root / "old"
        self.directory = self.root / "new"
        self.oldfile = self.original / "case_1.json"
        server.save_json_atomic(self.oldfile, server.build_default_annotation(META))
        self.source = self.oldfile.read_bytes()
        self.store = guided_server.GuideStore(Registry(), self.directory, self.original)
        self.data = payload(self.store.read("case_1"))
        self.data["phases"][0]["standard_phase_code"] = ENTRY

    def test_upgrade_preserves_open_form_and_archives_original(self):
        old = self.store.read("case_1")
        old["guide"].update(version=1, step="confirm", target_pack_id="appendectomy", choices={},
                            position=7, watched=[[0, 2]], source_pack_id=flow.GENERIC)
        old["phases"][0].update(standard_phase_code=REPAIR, phase_name_zh="重建修补")
        server.save_json_atomic(self.directory / "case_1.json", old)
        upgraded = guided_server.GuideStore(Registry(), self.directory, self.original).read("case_1")
        self.assertEqual(upgraded["phases"], old["phases"])
        for key in ("step", "target_pack_id", "position", "watched"):
            self.assertEqual(upgraded["guide"][key], old["guide"][key])
        backup = self.directory / ".history/case_1/v1-000000.json"
        self.assertEqual(json.loads(backup.read_text()), old)
        self.assertEqual(edit(upgraded, "confirm")["phases"], old["phases"])

    def test_optimistic_revision_and_idempotent_start(self):
        def save(token):
            try:
                self.store.save("case_1", dict(self.data, token=token))
                return True
            except flow.Conflict:
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(save, ("a", "b"))), 1)
        saved = self.store.read("case_1")
        self.assertEqual(saved["guide"]["revision"], 1)
        self.assertTrue((self.directory / ".history/case_1/000000.json").exists())
        second = guided_server.GuideStore(Registry(), self.directory, self.original, {"case_1": LC})
        self.assertEqual(second.read("case_1"), saved)
        self.assertEqual(self.source, self.oldfile.read_bytes())

    def test_disk_error_does_not_overwrite_previous_data(self):
        saved = self.store.read("case_1")
        with patch.object(server, "save_json_atomic", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.store.save("case_1", self.data)
        self.assertEqual(self.store.read("case_1"), saved)
        self.assertEqual(self.oldfile.read_bytes(), self.source)
        with self.assertRaises(ValueError):
            guided_server.GuideStore(Registry(), self.original, self.original)

    def test_same_case_full_editor_storage_and_export(self):
        cid = "case_1"
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), guided_server.make_handler(self.store))
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.shutdown)
        root = f"http://127.0.0.1:{httpd.server_port}"
        url = root + "/api/cases/" + cid

        def post(data, path="annotation"):
            req = urllib.request.Request(url + "/" + path, json.dumps(data).encode(),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=3) as response:
                return json.load(response)

        with urllib.request.urlopen(root + "/fine?case=" + cid, timeout=3) as page:
            self.assertEqual(page.geturl(), root + "/?case=" + cid)
        with urllib.request.urlopen(root + "/api/studio/packs", timeout=3) as response:
            packs = json.load(response)
            self.assertEqual(packs["l3_ontology"], server.get_all_packs()["l3_ontology"])
            for pack_id, pack in flow.PACKS.items():
                self.assertEqual(packs["packs"][pack_id]["key_events"], pack["key_events"])
        form = post(dict(self.data, action="advance", reviewAcknowledged=True))
        form["guide"]["target_pack_id"] = "appendectomy"
        ann = post(payload(form, "confirm"))
        with urllib.request.urlopen(root + "/fine?case=" + cid, timeout=3) as page:
            self.assertEqual(page.geturl(), root + "/fine?case=" + cid)
            html = page.read().decode()
            for asset in ["app.js", "studio.css", "fine.css"]:
                self.assertIn("/static/" + asset, html)
        req = fine_request(ann)
        saved = post(req)
        self.assertEqual(self.store.read(cid), saved)
        self.assertEqual(ann["phases"], saved["phases"])
        self.assertEqual(ann["l0_metadata"], saved["l0_metadata"])
        with self.assertRaises(urllib.error.HTTPError) as exc:
            post({"case_id": cid, "revision": req["revision"]}, "export")
        self.assertEqual(exc.exception.code, 409)

        video = {"video_id": "VID001", "video_index": 1, "global_start_sec": 0, "global_end_sec": 60,
                 "duration_sec": 60, "height": 480, "width": 640, "avg_fps": 25,
                 "abs_path": "test-video", "filename": "test.mp4"}
        meta = dict(META, videos=[video], video_count=1)
        timeline = {"times": [i / 25 for i in range(1500)], "sampled_5hz_frames": list(range(0, 1500, 5)),
                    "duration_seconds": 60, "source_frame_count": 1500}
        with patch.object(self.store.registry, "get_case_meta", return_value=meta), \
                patch.object(server, "get_exact_vfr_timeline", return_value=timeline):
            result = post({"case_id": cid, "revision": saved["guide"]["revision"]}, "export")
        self.assertTrue(result["ok"])
        output = self.directory / "exports" / cid
        self.assertEqual(Path(result["export_dir"]).resolve(), output.resolve())
        self.assertEqual(self.oldfile.read_bytes(), self.source)
        self.assertFalse((self.original / "exports").exists())
        for name in ["gt_case.json", "case_1.rubric.draft.json", "gt_summary.csv", "actions_l3.json"]:
            with urllib.request.urlopen(url + "/export_file/" + name, timeout=3) as response:
                self.assertEqual(response.read(), (output / name).read_bytes())
        gt = guided_server.read_json(output / "gt_case.json")
        self.assertEqual(gt["procedure_code"], flow.PACKS["appendectomy"]["procedure_code"])
        self.assertEqual(gt["phases"][0]["standard_phase_code"], ENTRY)
        self.assertEqual(gt["key_events"][0]["nearest_source_frame"], 180)
        actions = guided_server.read_json(output / "actions_l3.json")
        self.assertEqual([a["track"] for a in actions["actions"]], ["right_hand", "left_hand"])
        self.assertEqual(actions["uncertain_ranges"][0]["id"], "a3")
        self.assertEqual(actions["focus_windows"], req["edits"]["l3_focus_windows"])

    def test_http_save_and_conflict(self):
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), guided_server.make_handler(self.store))
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.shutdown)
        addr = f"http://127.0.0.1:{httpd.server_port}/api/cases/case_1/annotation"
        def post(data, origin=None):
            headers = {"Content-Type": "application/json"}
            if origin:
                headers["Origin"] = origin
            req = urllib.request.Request(addr, json.dumps(data).encode(), headers)
            with urllib.request.urlopen(req, timeout=3) as response:
                return json.load(response)
        with self.assertRaises(urllib.error.HTTPError) as exc:
            post(self.data, "https://example.com")
        self.assertEqual(exc.exception.code, 403)
        self.assertEqual(post(self.data)["guide"]["revision"], 1)
        with self.assertRaises(urllib.error.HTTPError) as exc:
            post(self.data)
        self.assertEqual(exc.exception.code, 409)


if __name__ == "__main__":
    unittest.main()
