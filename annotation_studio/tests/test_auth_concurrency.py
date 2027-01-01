"""Tests for account registration/login, password management, export with ID, and concurrent annotation."""
from concurrent.futures import ThreadPoolExecutor
import csv
from http.cookiejar import CookieJar
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from annotation_studio import auth, compare_annotators, guided_flow as flow, guided_server, server


VIDEO_1 = {
    "video_id": "VID001", "video_index": 1, "global_start_sec": 0, "global_end_sec": 60,
    "duration_sec": 60, "height": 480, "width": 640, "avg_fps": 25,
    "abs_path": "test-video-1", "filename": "VID001.mp4",
}
META_1 = {
    "case_id": "case_1", "display_name": "病例 1", "total_duration_sec": 60,
    "signature": [["VID001.mp4", 100, 1]], "videos": [VIDEO_1], "video_count": 1,
}
META_2 = {
    "case_id": "case_2", "display_name": "病例 2", "total_duration_sec": 60,
    "signature": [["VID001.mp4", 200, 1]], "videos": [VIDEO_1], "video_count": 1,
}
TIMELINE = {
    "times": [i / 25 for i in range(1500)],
    "sampled_5hz_frames": list(range(0, 1500, 5)),
    "duration_seconds": 60,
    "source_frame_count": 1500,
}


class TwoCaseRegistry:
    def __init__(self):
        self.cases = {"case_1": META_1, "case_2": META_2}

    def video_signature(self, cid):
        return self.cases[cid]["signature"]

    def get_case_meta(self, cid):
        return self.cases[cid]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HttpClient:
    def __init__(self, base_url):
        self.base = base_url
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar),
            _NoRedirect(),
        )

    def request(self, path, data=None, headers=None):
        hdrs = dict(headers or {})
        body = None
        if data is not None:
            body = json.dumps(data).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(self.base + path, data=body, headers=hdrs)
        try:
            with self.opener.open(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as err:
            return err.code, dict(err.headers), err.read()

    def json(self, path, data=None, headers=None):
        status, hdrs, raw = self.request(path, data, headers)
        return status, hdrs, json.loads(raw.decode("utf-8")) if raw else None


class AuthStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / ".auth"
        self.store = auth.AuthStore(self.root)

    def test_register_login_persistence_and_password_change(self):
        user = self.store.register("Dr_Zhang", "secret123", "张医生")
        self.assertEqual(user["user_id"], "dr_zhang")
        self.assertEqual(user["display_name"], "张医生")

        # Case-insensitive duplicate rejected
        with self.assertRaises(auth.AuthError) as ctx:
            self.store.register("dr_zhang", "another99")
        self.assertEqual(ctx.exception.status, 409)

        # Invalid username / traversal rejected
        for bad in ("../root", "a", "bad name", "a..b", "__proto__"):
            with self.assertRaises(auth.AuthError):
                self.store.register(bad, "secret123")

        # Weak password rejected
        with self.assertRaises(auth.AuthError):
            self.store.register("dr_li", "12345")

        # Login & session persistence across reload
        authed = self.store.authenticate("DR_ZHANG", "secret123", client_key="127.0.0.1")
        self.assertEqual(authed["user_id"], "dr_zhang")
        t1 = self.store.create_session("dr_zhang")
        t2 = self.store.create_session("dr_zhang")

        reloaded = auth.AuthStore(self.root)
        self.assertEqual(reloaded.get_user_by_token(t1)["user_id"], "dr_zhang")

        # Change password keeps current token and revokes other sessions
        reloaded.change_password("dr_zhang", "secret123", "newpass456", keep_token=t1)
        self.assertIsNotNone(reloaded.get_user_by_token(t1))
        self.assertIsNone(reloaded.get_user_by_token(t2))
        with self.assertRaises(auth.AuthError):
            reloaded.authenticate("dr_zhang", "secret123")
        self.assertEqual(reloaded.authenticate("dr_zhang", "newpass456")["user_id"], "dr_zhang")

    def test_brute_force_rate_limit_and_disable_register(self):
        self.store.register("dr_a", "password1")
        for _ in range(auth.LOGIN_MAX_FAILURES):
            with self.assertRaises(auth.AuthError) as ctx:
                self.store.authenticate("dr_a", "wrongpass", client_key="10.0.0.2")
            self.assertEqual(ctx.exception.status, 401)
        with self.assertRaises(auth.AuthError) as ctx:
            self.store.authenticate("dr_a", "password1", client_key="10.0.0.2")
        self.assertEqual(ctx.exception.status, 429)

        locked = auth.AuthStore(self.root, allow_register=False)
        with self.assertRaises(auth.AuthError) as ctx:
            locked.register("dr_b", "password2")
        self.assertEqual(ctx.exception.status, 403)


class ConcurrentAuthHttpTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.registry = TwoCaseRegistry()
        self.auth_store = auth.AuthStore(self.root / ".auth")
        self.workspaces = guided_server.WorkspaceManager(self.registry, self.root)
        self.httpd = server.ThreadingHTTPServer(
            ("127.0.0.1", 0),
            guided_server.make_handler(auth_store=self.auth_store, workspaces=self.workspaces, allow_lan=False),
        )
        self.addCleanup(self.httpd.server_close)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"

    def test_unauthenticated_redirects_and_401(self):
        anon = HttpClient(self.base)
        for page in ("/", "/fine?case=case_1", "/review"):
            status, hdrs, _ = anon.request(page)
            self.assertEqual(status, 303)
            self.assertTrue(hdrs["Location"].startswith("/login?next="))
        status, _, body = anon.json("/api/cases")
        self.assertEqual(status, 401)
        self.assertTrue(body["login_required"])
        status, _, me = anon.json("/api/auth/me")
        self.assertEqual(status, 200)
        self.assertTrue(me["auth_enabled"])
        self.assertFalse(me["authenticated"])

    def test_concurrent_multi_user_annotation_export_with_id_and_reviews(self):
        def run_doctor_workflow(spec):
            uid, dname, pwd, phase_code, target_pack, event_label = spec
            client = HttpClient(self.base)
            status, hdrs, reg = client.json("/api/auth/register", {
                "username": uid, "display_name": dname, "password": pwd,
            })
            self.assertEqual(status, 201, reg)
            self.assertEqual(reg["user"]["user_id"], uid)
            self.assertIn("HttpOnly", hdrs.get("Set-Cookie", ""))

            # Load case_1
            status, _, ann = client.json("/api/cases/case_1/annotation")
            self.assertEqual(status, 200)
            self.assertEqual(ann["guide"]["annotator_id"], uid)
            self.assertEqual(ann["l0_metadata"]["annotator_id"], uid)
            self.assertEqual(ann["l0_metadata"]["annotator_name"], dname)

            # L1 coarse save + advance
            ann["phases"][0]["standard_phase_code"] = phase_code
            status, _, ann = client.json("/api/cases/case_1/annotation", {
                "case_id": "case_1", "revision": ann["guide"]["revision"],
                "action": "advance", "reviewAcknowledged": True,
                "guide": ann["guide"], "phases": ann["phases"],
            })
            self.assertEqual(status, 200, ann)

            # Confirm procedure
            ann["guide"]["target_pack_id"] = target_pack
            status, _, ann = client.json("/api/cases/case_1/annotation", {
                "case_id": "case_1", "revision": ann["guide"]["revision"],
                "action": "confirm", "guide": ann["guide"],
            })
            self.assertEqual(status, 200, ann)

            # L2/L3 fine save (attempting to spoof annotator_id must be ignored by server)
            spoofed_l0 = dict(ann["l0_metadata"], annotator_id="spoofed_id")
            status, _, ann = client.json("/api/cases/case_1/annotation", {
                "case_id": "case_1", "revision": ann["guide"]["revision"],
                "action": "fine", "position": 10.0, "guide": ann["guide"],
                "edits": {
                    "pack_id": target_pack,
                    "l0_metadata": spoofed_l0,
                    "phases": ann["phases"],
                    "key_events": [{"id": "e1", "sec": 12.0, "type_id": "clip_applied", "label_zh": event_label}],
                    "l3_focus_windows": [],
                    "l3_actions": [{
                        "id": "a1", "track": "right_hand", "start_sec": 10.0, "end_sec": 14.0,
                        "instrument": "clip_applier", "verb": "clip", "direct_target": "cystic_duct",
                    }],
                },
            })
            self.assertEqual(status, 200, ann)
            self.assertEqual(ann["l0_metadata"]["annotator_id"], uid)

            # Export benchmark bundle
            status, _, exp = client.json("/api/cases/case_1/export", {
                "case_id": "case_1", "revision": ann["guide"]["revision"],
            })
            self.assertEqual(status, 200, exp)
            self.assertEqual(exp["annotator_id"], uid)

            # Verify every exported file contains annotator_id and download filename carries uid
            for fname in ("gt_case.json", "case_1.rubric.draft.json", "actions_l3.json", "gt_summary.csv"):
                st, fhdrs, raw = client.request(f"/api/cases/case_1/export_file/{fname}")
                self.assertEqual(st, 200)
                self.assertIn(f"{uid}_{fname}", fhdrs.get("Content-Disposition", ""))
                if fname.endswith(".json"):
                    parsed = json.loads(raw.decode("utf-8"))
                    self.assertEqual(parsed["annotator_id"], uid)
                    if fname == "gt_case.json":
                        self.assertEqual(parsed["procedure_code"], flow.PACKS[target_pack]["procedure_code"])
                        self.assertEqual(parsed["phases"][0]["standard_phase_code"], phase_code)
                        self.assertEqual(parsed["key_events"][0]["event_type_zh"], event_label)
                else:
                    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
                    self.assertTrue(rows)
                    self.assertTrue(all(r["annotator_id"] == uid for r in rows))

            # Concurrent model review isolation per doctor
            status, _, batch = client.json("/api/reviews", {
                "title": f"{uid}_batch",
                "predictions": [{
                    "case_id": "case_1", "model_name": "m1", "target_videos": ["VID001"],
                    "phases": [{"video_id": "VID001", "start_sec": 0, "end_sec": 10, "phase_name_zh": "阶段"}],
                }],
            })
            self.assertEqual(status, 201, batch)
            self.assertEqual(batch["reviewer_id"], uid)
            st, chdrs, csv_raw = client.request(f"/api/reviews/{batch['id']}/scores.csv")
            self.assertEqual(st, 200)
            self.assertIn(f"{uid}_scores.csv", chdrs.get("Content-Disposition", ""))
            self.assertIn(uid, csv_raw.decode("utf-8-sig"))
            return uid

        doctors = [
            ("dr_zhang", "张医生", "pass_zhang", "U_P01_access_exploration", "hospital_lc", "夹闭胆囊管"),
            ("dr_li", "李医生", "pass_li_99", "U_P03_vascular_pedicle_control", "appendectomy", "离断阑尾"),
            ("dr_wang", "王医生", "pass_wang1", "U_P05_reconstruction_repair", "hernia_repair", "补片固定"),
        ]
        with patch.object(server, "get_exact_vfr_timeline", return_value=TIMELINE):
            with ThreadPoolExecutor(max_workers=3) as pool:
                done = list(pool.map(run_doctor_workflow, doctors))
        self.assertEqual(set(done), {"dr_zhang", "dr_li", "dr_wang"})

        # Verify multi-rater comparison directly reads the per-user annotator folders
        dirs = [self.root / "annotators" / d[0] for d in doctors]
        report = compare_annotators.compare_directories(dirs)
        self.assertEqual(report["shared_cases"], 1)
        self.assertEqual(len(report["cases"][0]["pairs"]), 3)

    def test_same_user_concurrent_tabs_and_account_management(self):
        c1 = HttpClient(self.base)
        status, _, _ = c1.json("/api/auth/register", {
            "username": "dr_solo", "display_name": "陈医生", "password": "initial123",
        })
        self.assertEqual(status, 201)

        # Same user, two concurrent tabs on DIFFERENT cases -> both succeed
        _, _, ann1 = c1.json("/api/cases/case_1/annotation")
        _, _, ann2 = c1.json("/api/cases/case_2/annotation")
        ann1["phases"][0]["standard_phase_code"] = "U_P01_access_exploration"
        ann2["phases"][0]["standard_phase_code"] = "U_P02_adhesiolysis_exposure"

        def save_case(cid, ann):
            return c1.json(f"/api/cases/{cid}/annotation", {
                "case_id": cid, "revision": ann["guide"]["revision"],
                "action": "save", "guide": ann["guide"], "phases": ann["phases"],
            })[0]

        with ThreadPoolExecutor(2) as pool:
            f1 = pool.submit(save_case, "case_1", ann1)
            f2 = pool.submit(save_case, "case_2", ann2)
            self.assertEqual((f1.result(), f2.result()), (200, 200))

        # Same user, two concurrent tabs on SAME case with stale revision -> one 200, one 409
        _, _, latest = c1.json("/api/cases/case_1/annotation")
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: save_case("case_1", latest), range(2)))
        self.assertEqual(sorted(results), [200, 409])

        # Second login session + password change revokes second session
        c2 = HttpClient(self.base)
        st, _, _ = c2.json("/api/auth/login", {"username": "dr_solo", "password": "initial123"})
        self.assertEqual(st, 200)
        st, _, _ = c1.json("/api/auth/password", {"current_password": "initial123", "new_password": "updated456"})
        self.assertEqual(st, 200)
        self.assertEqual(c1.json("/api/cases")[0], 200)
        self.assertEqual(c2.json("/api/cases")[0], 401)

        # Profile update + logout
        st, _, prof = c1.json("/api/auth/profile", {"display_name": "陈主任"})
        self.assertEqual(st, 200)
        self.assertEqual(prof["user"]["display_name"], "陈主任")
        st, _, _ = c1.json("/api/auth/logout", {})
        self.assertEqual(st, 200)
        self.assertEqual(c1.json("/api/cases")[0], 401)

    def test_lan_mode_csrf_and_host_validation(self):
        lan_httpd = server.ThreadingHTTPServer(
            ("127.0.0.1", 0),
            guided_server.make_handler(auth_store=self.auth_store, workspaces=self.workspaces, allow_lan=True),
        )
        self.addCleanup(lan_httpd.server_close)
        threading.Thread(target=lan_httpd.serve_forever, daemon=True).start()
        self.addCleanup(lan_httpd.shutdown)
        lan = HttpClient(f"http://127.0.0.1:{lan_httpd.server_port}")

        # Same-origin LAN Host header works
        lan_host = f"192.168.1.50:{lan_httpd.server_port}"
        st, _, _ = lan.json("/api/auth/register", {"username": "dr_lan", "password": "lanpass123"}, headers={
            "Host": lan_host, "Origin": "http://" + lan_host,
        })
        self.assertEqual(st, 201)

        # Cross-origin Origin rejected with 403
        st, _, _ = lan.json("/api/auth/login", {"username": "dr_lan", "password": "lanpass123"}, headers={
            "Host": lan_host, "Origin": "https://evil.example",
        })
        self.assertEqual(st, 403)

        # Cross-site Sec-Fetch-Site rejected with 403
        st, _, _ = lan.json("/api/auth/login", {"username": "dr_lan", "password": "lanpass123"}, headers={
            "Host": lan_host, "Sec-Fetch-Site": "cross-site",
        })
        self.assertEqual(st, 403)


if __name__ == "__main__":
    unittest.main()
