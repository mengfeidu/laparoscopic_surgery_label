#!/usr/bin/env python3
"""Run the guided, fine, and review editors with multi-user auth and concurrent storage."""
import argparse
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import re
import threading
from urllib.parse import parse_qs, quote, unquote, urlparse

if __package__:
    from . import auth, guided_flow as flow, review, server
else:
    import auth
    import guided_flow as flow
    import review
    import server

STATIC = Path(__file__).resolve().parent / "guided"
STUDIO_STATIC = STATIC.parent / "static"
DEFAULT_STORAGE = server.STUDIO_DIR / "guided_annotations"
MAX_BODY = 8 * 1024 * 1024
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
PUBLIC_STATIC_PATHS = frozenset({
    "/static/login.css",
    "/static/login.mjs",
    "/static/account.mjs",
    "/static/common.css",
    "/static/icon.svg",
})
HTML_PAGE_PATHS = frozenset({"/", "/index.html", "/fine", "/review"})


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _safe_next_url(raw):
    if not isinstance(raw, str) or not raw.startswith("/") or raw.startswith("//"):
        return "/"
    parsed = urlparse(raw)
    if parsed.scheme or parsed.netloc:
        return "/"
    return raw


class GuideStore:
    def __init__(
        self,
        registry,
        directory,
        import_dir=None,
        presets=None,
        annotator_id="",
        annotator_name="",
        lazy=False,
    ):
        self.registry = registry
        self.annotator_id = str(annotator_id or "").strip()
        if self.annotator_id and not flow.ANNOTATOR_RE.fullmatch(self.annotator_id):
            raise ValueError("标注专家账号标识仅支持字母、数字、点、下划线和连字符（1–64 字符）")
        self.annotator_name = str(annotator_name or self.annotator_id).strip()
        self.root = directory.resolve()
        self.import_dir = import_dir
        self.presets = dict(presets or {})
        self.lazy = bool(lazy)
        self._locks_guard = threading.Lock()
        self._case_locks = {}
        self.lock = threading.Lock()
        if self.root == server.ANNOTATIONS_DIR.resolve() or (import_dir and self.root == import_dir.resolve()):
            raise ValueError("新旧标注必须保存在不同目录")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.lazy:
            for cid in registry.cases:
                self._ensure_seeded_on_disk(cid)

    def _case_lock(self, cid):
        with self._locks_guard:
            lock = self._case_locks.get(cid)
            if lock is None:
                lock = threading.Lock()
                self._case_locks[cid] = lock
            return lock

    def _seed_doc(self, cid):
        meta = self.registry.get_case_meta(cid)
        previous = self.import_dir / f"{cid}.json" if self.import_dir else None
        old = read_json(previous) if previous and previous.is_file() else None
        ann = flow.seed(meta, old, self.presets.get(cid), annotator_id=self.annotator_id)
        if self.annotator_name:
            ann["l0_metadata"]["annotator_name"] = self.annotator_name
        ann["guide"]["signature"] = meta["signature"]
        return ann

    def _ensure_seeded_on_disk(self, cid):
        path = self.path(cid)
        meta = self.registry.get_case_meta(cid)
        if path.exists():
            ann = read_json(path)
            if ann["case_id"] != cid or ann["guide"].get("signature") != meta["signature"]:
                raise ValueError(f"{cid} 与已保存的视频不匹配，请指定单独的标注目录")
            if ann["guide"]["version"] != flow.VERSION:
                upgraded = flow.migrate(ann, meta["total_duration_sec"])
                rev = ann["guide"]["revision"]
                server.save_json_atomic(self.root / ".history" / cid / f"v1-{rev:06d}.json", ann)
                server.save_json_atomic(path, upgraded)
            return
        ann = self._seed_doc(cid)
        server.save_json_atomic(path, ann)

    def _read_locked(self, cid):
        path = self.path(cid)
        if not path.exists():
            return self._seed_doc(cid)
        ann = read_json(path)
        meta = self.registry.get_case_meta(cid)
        if ann["case_id"] != cid or ann["guide"].get("signature") != meta["signature"]:
            raise ValueError(f"{cid} 与已保存的视频不匹配，请指定单独的标注目录")
        if ann["guide"]["version"] != flow.VERSION:
            upgraded = flow.migrate(ann, meta["total_duration_sec"])
            rev = ann["guide"]["revision"]
            server.save_json_atomic(self.root / ".history" / cid / f"v1-{rev:06d}.json", ann)
            server.save_json_atomic(path, upgraded)
            ann = upgraded
        if self.annotator_id:
            ann["guide"]["annotator_id"] = self.annotator_id
            ann["l0_metadata"]["annotator_id"] = self.annotator_id
            if self.annotator_name and not ann["l0_metadata"].get("annotator_name"):
                ann["l0_metadata"]["annotator_name"] = self.annotator_name
        return ann

    def path(self, cid):
        if cid not in self.registry.cases:
            raise KeyError(cid)
        return self.root / f"{cid}.json"

    def read(self, cid):
        with self._case_lock(cid):
            return self._read_locked(cid)

    def list_cases(self):
        result = []
        for cid, case in self.registry.cases.items():
            path = self.path(cid)
            if self.lazy and not path.exists():
                result.append({
                    "case_id": cid, "display_name": case["display_name"],
                    "step": "coarse", "deferred": False,
                    "video_count": len(case.get("mp4_files", [])),
                    "selected": 0, "total": 1,
                })
                continue
            ann = self.read(cid)
            g = ann["guide"]
            result.append({
                "case_id": cid, "display_name": case["display_name"],
                "step": g["step"], "deferred": g["deferred"],
                "video_count": len(case.get("mp4_files", [])),
                "selected": sum(bool(p["standard_phase_code"] or p.get("rough_pending"))
                                for p in ann["phases"]),
                "total": len(ann["phases"]),
            })
        return result

    def save(self, cid, data):
        with self._case_lock(cid):
            before = self._read_locked(cid)
            duration = self.registry.get_case_meta(cid)["total_duration_sec"]
            after = flow.apply_edit(before, data, duration)
            if self.annotator_id:
                after["guide"]["annotator_id"] = self.annotator_id
                after["l0_metadata"]["annotator_id"] = self.annotator_id
                if self.annotator_name and not after["l0_metadata"].get("annotator_name"):
                    after["l0_metadata"]["annotator_name"] = self.annotator_name
            # Save state transitions and structural edits, but not every playback tick.
            if (data["action"] != "save" or before["phases"] != after["phases"]
                    or before["guide"]["target_pack_id"] != after["guide"]["target_pack_id"]):
                rev = before["guide"]["revision"]
                server.save_json_atomic(self.root / ".history" / cid / f"{rev:06d}.json", before)
            server.save_json_atomic(self.path(cid), after)
            return after

    def export(self, cid, data):
        with self._case_lock(cid):
            ann = self._read_locked(cid)
            if data.get("case_id") != cid or data.get("revision") != ann["guide"]["revision"]:
                raise flow.Conflict("病例已更新，请刷新后再导出")
            flow.check(ann["guide"]["step"] == "done", "请先确认术式")
            if self.annotator_id:
                ann["guide"]["annotator_id"] = self.annotator_id
                ann["l0_metadata"]["annotator_id"] = self.annotator_id
                if self.annotator_name and not ann["l0_metadata"].get("annotator_name"):
                    ann["l0_metadata"]["annotator_name"] = self.annotator_name
            return server.export_benchmark_bundle(self.registry.get_case_meta(cid), ann, output_root=self.root)


class WorkspaceManager:
    """Provides isolated, concurrent per-user GuideStore and ReviewStore workspaces."""

    def __init__(self, registry, storage_root, import_dir=None, presets=None):
        self.registry = registry
        self.storage_root = storage_root.resolve()
        self.annotators_root = self.storage_root / "annotators"
        self.annotators_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.import_dir = import_dir
        self.presets = dict(presets or {})
        self._lock = threading.Lock()
        self._workspaces = {}

    def for_user(self, user):
        uid = user["user_id"]
        dname = user.get("display_name") or uid
        with self._lock:
            entry = self._workspaces.get(uid)
            if entry is None:
                user_dir = self.annotators_root / uid
                store = GuideStore(
                    self.registry,
                    user_dir,
                    self.import_dir,
                    self.presets,
                    annotator_id=uid,
                    annotator_name=dname,
                    lazy=True,
                )
                reviews = review.ReviewStore(self.registry, store.root / "reviews", reviewer_id=uid)
                entry = (store, reviews)
                self._workspaces[uid] = entry
            else:
                entry[0].annotator_name = dname
            return entry


def make_handler(store=None, *, auth_store=None, workspaces=None, allow_lan=False):
    if auth_store is not None:
        if workspaces is None:
            if store is None:
                raise ValueError("auth_store requires either workspaces or store")
            workspaces = WorkspaceManager(store.registry, store.root, store.import_dir, store.presets)
        registry = workspaces.registry
        single_reviews = None
    else:
        if store is None:
            raise ValueError("store is required when auth_store is not provided")
        registry = store.registry
        single_reviews = review.ReviewStore(registry, store.root / "reviews", store.annotator_id)

    packs = flow.ui_packs()
    fine_packs = server.get_all_packs().copy()
    fine_packs.pop("packs_source_dir", None)
    # Use the original editor document and its ES modules, with a local theme override.
    html = (STUDIO_STATIC / "index.html").read_text(encoding="utf-8")
    fine_html = html.replace('href="/static/styles.css"', 'href="/static/studio.css"').replace(
        "</head>", '<link rel="stylesheet" href="/static/fine.css">'
        '<link rel="icon" href="/static/icon.svg"></head>').encode("utf-8")

    class GuideHandler(server.make_handler(registry)):
        def handle(self):
            # Scrubbing and case switches often cancel an HTTP stream mid-transfer.
            try:
                super().handle()
            except (ConnectionResetError, BrokenPipeError):
                pass

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
            super().end_headers()

        def _send_json_with_cookie(self, obj, status=200, set_cookie=None):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if set_cookie:
                self.send_header("Set-Cookie", set_cookie)
            self.end_headers()
            self.wfile.write(body)

        def _redirect(self, location):
            self.send_response(303)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _session_token(self):
            raw_cookie = self.headers.get("Cookie")
            if not raw_cookie:
                return None
            jar = SimpleCookie()
            try:
                jar.load(raw_cookie)
            except Exception:
                return None
            morsel = jar.get(auth.SESSION_COOKIE_NAME)
            return morsel.value if morsel else None

        def _current_user(self):
            if auth_store is None:
                return None
            return auth_store.get_user_by_token(self._session_token())

        def _cookie_header(self, token, max_age):
            return (
                f"{auth.SESSION_COOKIE_NAME}={token}; HttpOnly; SameSite=Lax; "
                f"Path=/; Max-Age={int(max_age)}"
            )

        def local_request(self, is_post=False):
            port = self.server.server_port
            host = self.headers.get("Host") or ""
            origin = self.headers.get("Origin")
            if not host or any(ch.isspace() for ch in host):
                return False
            if not allow_lan:
                return (host in (f"127.0.0.1:{port}", f"localhost:{port}")
                        and (origin is None or origin == "http://" + host))
            if origin is not None and origin not in ("http://" + host, "https://" + host):
                return False
            if is_post:
                sec_fetch = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
                if sec_fetch and sec_fetch not in ("same-origin", "none"):
                    return False
            return True

        def _resolve_workspace(self, user):
            if auth_store is not None:
                return workspaces.for_user(user)
            return store, single_reviews

        def do_GET(self):
            if not self.local_request(is_post=False):
                return self._send_json({"error": "非法请求来源"}, 403)
            parsed = urlparse(self.path)
            path = unquote(parsed.path)

            if path == "/api/auth/me":
                user = self._current_user()
                return self._send_json({
                    "auth_enabled": auth_store is not None,
                    "authenticated": user is not None,
                    "allow_register": auth_store.allow_register if auth_store is not None else False,
                    "user": user,
                })

            if path == "/login":
                if auth_store is None:
                    return self._redirect("/")
                if self._current_user() is not None:
                    nxt = _safe_next_url(parse_qs(parsed.query).get("next", ["/"])[0])
                    return self._redirect(nxt)
                return self._send_file(STATIC / "login.html", "text/html; charset=utf-8")

            if path in PUBLIC_STATIC_PATHS:
                mime = "text/javascript; charset=utf-8" if path.endswith((".js", ".mjs")) else None
                return self._send_file(STATIC / Path(path).name, mime)

            user = self._current_user()
            if auth_store is not None and user is None:
                if path in HTML_PAGE_PATHS:
                    return self._redirect("/login?next=" + quote(self.path, safe=""))
                return self._send_json({"error": "请先登录", "login_required": True}, 401)

            active_store, active_reviews = self._resolve_workspace(user)

            if path == "/review":
                return self._send_file(STATIC / "review.html", "text/html; charset=utf-8")
            if path == "/api/reviews":
                return self._send_json({
                    "batches": active_reviews.list(),
                    "reviewer_id": active_reviews.reviewer_id,
                    "reviewer_name": active_store.annotator_name,
                })
            match_review = re.fullmatch(r"/api/reviews/([a-f0-9]{32})(?:/(report\.json|scores\.csv))?", path)
            if match_review:
                try:
                    batch = active_reviews.read(match_review[1])
                except KeyError:
                    return self._send_json({"error": "找不到审核批次"}, 404)
                filename = match_review[2]
                if not filename:
                    return self._send_json(review.report(batch))
                if filename == "scores.csv":
                    body, mime = review.score_csv(batch), "text/csv"
                else:
                    body = json.dumps(review.report(batch), ensure_ascii=False, indent=2).encode("utf-8")
                    mime = "application/json"
                dl_name = f"{active_reviews.reviewer_id}_{filename}" if active_reviews.reviewer_id else filename
                self.send_response(200)
                self.send_header("Content-Type", mime + "; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{dl_name}"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return self.wfile.write(body)
            if path == "/fine":
                cid = parse_qs(parsed.query).get("case", [""])[0]
                if cid not in registry.cases or active_store.read(cid)["guide"]["step"] != "done":
                    return self._redirect("/?case=" + quote(cid) if cid in registry.cases else "/")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(fine_html)))
                self.end_headers()
                return self.wfile.write(fine_html)
            if path in ("/static/app.js", "/static/timeline.js", "/static/l3.js"):
                return self._send_file(STUDIO_STATIC / Path(path).name, "text/javascript; charset=utf-8")
            if path == "/static/studio.css":
                return self._send_file(STUDIO_STATIC / "styles.css", "text/css; charset=utf-8")
            if path == "/api/studio/packs":
                return self._send_json(fine_packs)
            if path in ("/", "/index.html"):
                return self._send_file(STATIC / "index.html", "text/html; charset=utf-8")
            if re.fullmatch(r"/static/[a-z0-9_-]+\.(css|js|mjs|svg)", path):
                mime = "text/javascript; charset=utf-8" if path.endswith((".js", ".mjs")) else None
                return self._send_file(STATIC / Path(path).name, mime)
            if path == "/api/packs":
                return self._send_json({"packs": packs})
            if path == "/api/cases":
                return self._send_json({
                    "cases": active_store.list_cases(),
                    "annotator_id": active_store.annotator_id,
                    "annotator_name": active_store.annotator_name,
                })
            match = re.fullmatch(r"/api/cases/([^/]+)/(.+)", path)
            if not match or match[1] not in registry.cases:
                return self._send_json({"error": "找不到病例"}, 404)
            cid, resource = match.groups()
            if resource == "annotation":
                return self._send_json(active_store.read(cid))
            if resource == "meta":
                meta = registry.get_case_meta(cid)
                videos = [{k: v for k, v in item.items() if k in
                           ("video_id", "video_index", "filename", "duration_sec", "global_start_sec",
                            "global_end_sec", "avg_fps", "width", "height")}
                          for item in meta["videos"]]
                return self._send_json({"case_id": cid, "videos": videos, "video_count": len(videos),
                                        "total_duration_sec": meta["total_duration_sec"]})
            if resource == "thumbs":
                job = registry.ensure_thumbnails_async(cid)
                return self._send_json({k: job[k] for k in ("status", "thumbs", "non_surgical_candidates",
                                                          "done", "total") if k in job})
            if resource.startswith("export_file/"):
                filename = resource.removeprefix("export_file/")
                if filename in ("gt_case.json", f"{cid}.rubric.draft.json", "gt_summary.csv", "actions_l3.json"):
                    dl_name = f"{active_store.annotator_id}_{filename}" if active_store.annotator_id else filename
                    return self._send_file(active_store.root / "exports" / cid / filename, download_name=dl_name)
            if re.fullmatch(r"video/[^/]+|thumb/[\w.-]+\.jpg", resource):
                # Preserve range requests, clip lookup and existing thumbnail caching.
                return super().do_GET()
            return self._send_json({"error": "找不到资源"}, 404)

        def do_POST(self):
            self.close_connection = True
            path = unquote(urlparse(self.path).path)
            if not self.local_request(is_post=True):
                return self._send_json({"error": "非法请求来源"}, 403)

            if path == "/api/auth/logout":
                if auth_store is not None:
                    auth_store.revoke_session(self._session_token())
                return self._send_json_with_cookie({"ok": True}, 200, self._cookie_header("", 0))

            if path in ("/api/auth/login", "/api/auth/register", "/api/auth/password", "/api/auth/profile"):
                if auth_store is None:
                    return self._send_json({"error": "当前服务未启用账号登录模式"}, 400)
                if self.headers.get_content_type() != "application/json":
                    return self._send_json({"error": "需要 JSON 数据"}, 415)
                try:
                    length = int(self.headers.get("Content-Length", 0))
                    if not 0 < length <= 64 * 1024:
                        return self._send_json({"error": "请求大小超出限制"}, 413)
                    data = json.loads(self.rfile.read(length))
                    flow.check(isinstance(data, dict), "请求格式必须是 JSON 对象")
                    client_ip = self.client_address[0] if self.client_address else ""
                    if path == "/api/auth/register":
                        user = auth_store.register(
                            data.get("username"),
                            data.get("password"),
                            data.get("display_name", ""),
                        )
                        token = auth_store.create_session(user["user_id"])
                        return self._send_json_with_cookie(
                            {"ok": True, "user": user},
                            201,
                            self._cookie_header(token, auth_store.session_ttl_sec),
                        )
                    if path == "/api/auth/login":
                        user = auth_store.authenticate(
                            data.get("username"),
                            data.get("password"),
                            client_key=client_ip,
                        )
                        token = auth_store.create_session(user["user_id"])
                        return self._send_json_with_cookie(
                            {"ok": True, "user": user},
                            200,
                            self._cookie_header(token, auth_store.session_ttl_sec),
                        )
                    token = self._session_token()
                    user = auth_store.get_user_by_token(token)
                    if user is None:
                        return self._send_json({"error": "请先登录", "login_required": True}, 401)
                    if path == "/api/auth/password":
                        auth_store.change_password(
                            user["user_id"],
                            data.get("current_password"),
                            data.get("new_password"),
                            keep_token=token,
                        )
                        return self._send_json({"ok": True})
                    updated = auth_store.update_profile(user["user_id"], data.get("display_name", ""))
                    workspaces.for_user(updated)
                    return self._send_json({"ok": True, "user": updated})
                except auth.AuthError as exc:
                    return self._send_json({"error": str(exc)}, exc.status)
                except (ValueError, TypeError) as exc:
                    return self._send_json({"error": str(exc)}, 400)

            user = self._current_user()
            if auth_store is not None and user is None:
                return self._send_json({"error": "请先登录", "login_required": True}, 401)

            active_store, active_reviews = self._resolve_workspace(user)
            match = re.fullmatch(r"/api/cases/([^/]+)/(annotation|export)", path)
            match_review = re.fullmatch(r"/api/reviews(?:/([a-f0-9]{32}))?", path)
            if not match_review and (not match or match[1] not in registry.cases):
                return self._send_json({"error": "找不到病例"}, 404)
            if self.headers.get_content_type() != "application/json":
                return self._send_json({"error": "需要 JSON 数据"}, 415)
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= MAX_BODY:
                    return self._send_json({"error": "标注大小超出限制"}, 413)
                data = json.loads(self.rfile.read(length))
                if match_review:
                    flow.check(isinstance(data, dict), "审核数据必须是 JSON 对象")
                    if not match_review[1]:
                        # Do not persist NaN/Infinity, which are not valid client-side JSON.
                        json.dumps(data, allow_nan=False, ensure_ascii=False).encode("utf-8")
                        return self._send_json(review.report(active_reviews.create(data)), 201)
                    batch = active_reviews.update(match_review[1], data)
                    return self._send_json({k: batch[k] for k in ("revision", "updated_at", "decisions",
                                                                 "omissions", "case_notes")} |
                                           {"scores": review.score_batch(batch)})
                if match[2] == "export":
                    return self._send_json({"ok": True, **active_store.export(match[1], data)})
                saved = active_store.save(match[1], data)
            except flow.Conflict as exc:
                return self._send_json({"error": str(exc)}, 409)
            except KeyError:
                if match_review:
                    return self._send_json({"error": "找不到审核批次"}, 404)
                return self._send_json({"error": "标注格式不完整，请检查后重试"}, 400)
            except (TypeError, AttributeError, OverflowError, RecursionError):
                return self._send_json({"error": "标注格式不完整，请检查后重试"}, 400)
            except ValueError as exc:
                return self._send_json({"error": str(exc)}, 400)
            except OSError:
                return self._send_json({"error": "本机文件写入失败，请检查磁盘空间和访问权限后重试"}, 500)
            return self._send_json(saved)

    return GuideHandler


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--annotations-dir", type=Path, default=None,
                        help="标注存储根目录（多用户登录模式默认将各专家保存在 <dir>/annotators/<user_id>/）")
    parser.add_argument("--annotator", type=str, default="",
                        help="单人免登录模式（配合 --no-auth）使用的专家账号标识，如 dr_zhang")
    parser.add_argument("--import-dir", type=Path, help="只在首次载入时读取原版标注")
    parser.add_argument("--presets", type=Path, help="经过核实的病例编号到术式包编号的 JSON 对照表")
    parser.add_argument("--host", type=str, default="127.0.0.1",
                        help="监听地址；默认 127.0.0.1，多人局域网并发标注可设为 0.0.0.0")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--no-auth", action="store_true",
                        help="关闭登录鉴权（仅限本机 127.0.0.1 单人调试）")
    parser.add_argument("--disable-register", action="store_true",
                        help="关闭网页自助注册（仅允许管理员通过 auth.py 创建的账号登录）")
    args = parser.parse_args()
    allow_lan = args.host not in LOOPBACK_HOSTS
    if allow_lan and args.no_auth:
        parser.error("多人局域网并发模式（--host 非本机地址）必须启用账号登录，不能同时使用 --no-auth")

    registry = server.CaseRegistry([args.data_root.expanduser().resolve()])
    if not registry.cases:
        parser.error("目录下没有病例视频")

    presets = read_json(args.presets) if args.presets else {}
    if args.no_auth:
        annotator_id = (args.annotator or "").strip()
        storage_dir = args.annotations_dir or (
            DEFAULT_STORAGE / "annotators" / annotator_id if annotator_id else DEFAULT_STORAGE
        )
        store = GuideStore(registry, storage_dir, args.import_dir, presets, annotator_id=annotator_id)
        handler = make_handler(store, allow_lan=False)
        mode_hint = f"免登录单人模式（专家：{annotator_id or '未指定'}，目录：{store.root}）"
    else:
        storage_root = (args.annotations_dir or DEFAULT_STORAGE).resolve()
        auth_store = auth.AuthStore(storage_root / ".auth", allow_register=not args.disable_register)
        workspaces = WorkspaceManager(registry, storage_root, args.import_dir, presets)
        handler = make_handler(auth_store=auth_store, workspaces=workspaces, allow_lan=allow_lan)
        reg_text = "开放注册" if auth_store.allow_register else "仅已有账号登录"
        mode_hint = f"多专家并发登录模式（{reg_text}，目录：{workspaces.annotators_root}）"

    with server.ThreadingHTTPServer((args.host, args.port), handler) as httpd:
        display_host = "127.0.0.1" if args.host == "0.0.0.0" else args.host
        print(
            f"引导标注已加载 {len(registry.cases)} 例 · {mode_hint} · "
            f"请打开 http://{display_host}:{httpd.server_port}/",
            flush=True,
        )
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
