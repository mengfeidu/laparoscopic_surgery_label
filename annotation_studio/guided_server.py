#!/usr/bin/env python3
"""Run the guided and full editors on loopback with isolated case storage."""
import argparse
import json
import os
from pathlib import Path
import re
import threading
from urllib.parse import parse_qs, quote, unquote, urlparse

if __package__:
    from . import guided_flow as flow, server
else:
    import guided_flow as flow
    import server

STATIC = Path(__file__).resolve().parent / "guided"
STUDIO_STATIC = STATIC.parent / "static"
DEFAULT_STORAGE = server.STUDIO_DIR / "guided_annotations"
MAX_BODY = 8 * 1024 * 1024


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


class GuideStore:
    def __init__(self, registry, directory, import_dir=None, presets=None, annotator_id=""):
        self.registry = registry
        self.annotator_id = str(annotator_id or "").strip()
        if self.annotator_id and not flow.ANNOTATOR_RE.fullmatch(self.annotator_id):
            raise ValueError("标注专家账号标识仅支持字母、数字、点、下划线和连字符（1–64 字符）")
        self.root = directory.resolve()
        self.lock = threading.Lock()
        if self.root == server.ANNOTATIONS_DIR.resolve() or (import_dir and self.root == import_dir.resolve()):
            raise ValueError("新旧标注必须保存在不同目录")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        for cid in registry.cases:
            path = self.path(cid)
            meta = registry.get_case_meta(cid)
            if path.exists():
                ann = self.read(cid)
                if ann["case_id"] != cid or ann["guide"].get("signature") != meta["signature"]:
                    raise ValueError(f"{cid} 与已保存的视频不匹配，请指定单独的标注目录")
                if ann["guide"]["version"] != flow.VERSION:
                    upgraded = flow.migrate(ann, meta["total_duration_sec"])
                    rev = ann["guide"]["revision"]
                    server.save_json_atomic(self.root / ".history" / cid / f"v1-{rev:06d}.json", ann)
                    server.save_json_atomic(path, upgraded)
                continue
            previous = import_dir / path.name if import_dir else None
            old = read_json(previous) if previous and previous.is_file() else None
            ann = flow.seed(meta, old, (presets or {}).get(cid), annotator_id=self.annotator_id)
            ann["guide"]["signature"] = meta["signature"]
            server.save_json_atomic(path, ann)

    def path(self, cid):
        if cid not in self.registry.cases:
            raise KeyError(cid)
        return self.root / f"{cid}.json"

    def read(self, cid):
        return read_json(self.path(cid))

    def list_cases(self):
        result = []
        for cid, case in self.registry.cases.items():
            ann = self.read(cid)
            g = ann["guide"]
            result.append({"case_id": cid, "display_name": case["display_name"],
                           "step": g["step"], "deferred": g["deferred"],
                           "video_count": len(case.get("mp4_files", [])),
                           "selected": sum(bool(p["standard_phase_code"] or p.get("rough_pending"))
                                           for p in ann["phases"]), "total": len(ann["phases"])})
        return result

    def save(self, cid, data):
        with self.lock:
            before = self.read(cid)
            duration = self.registry.get_case_meta(cid)["total_duration_sec"]
            after = flow.apply_edit(before, data, duration)
            # Save state transitions and structural edits, but not every playback tick.
            if (data["action"] != "save" or before["phases"] != after["phases"]
                    or before["guide"]["target_pack_id"] != after["guide"]["target_pack_id"]):
                rev = before["guide"]["revision"]
                server.save_json_atomic(self.root / ".history" / cid / f"{rev:06d}.json", before)
            server.save_json_atomic(self.path(cid), after)
            return after

    def export(self, cid, data):
        with self.lock:
            ann = self.read(cid)
            if data.get("case_id") != cid or data.get("revision") != ann["guide"]["revision"]:
                raise flow.Conflict("病例已更新，请刷新后再导出")
            flow.check(ann["guide"]["step"] == "done", "请先确认术式")
            return server.export_benchmark_bundle(self.registry.get_case_meta(cid), ann, output_root=self.root)


def make_handler(store):
    registry = store.registry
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

        def local_request(self):
            port = self.server.server_port
            host = self.headers.get("Host")
            origin = self.headers.get("Origin")
            return (host in (f"127.0.0.1:{port}", f"localhost:{port}")
                    and (origin is None or origin == "http://" + host))

        def do_GET(self):
            if not self.local_request():
                return self._send_json({"error": "仅可从本机访问"}, 403)
            path = unquote(urlparse(self.path).path)
            if path == "/fine":
                cid = parse_qs(urlparse(self.path).query).get("case", [""])[0]
                if cid not in registry.cases or store.read(cid)["guide"]["step"] != "done":
                    self.send_response(303)
                    self.send_header("Location", "/?case=" + quote(cid) if cid in registry.cases else "/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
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
                return self._send_json({"cases": store.list_cases(), "annotator_id": store.annotator_id})
            match = re.fullmatch(r"/api/cases/([^/]+)/(.+)", path)
            if not match or match[1] not in registry.cases:
                return self._send_json({"error": "找不到病例"}, 404)
            cid, resource = match.groups()
            if resource == "annotation":
                return self._send_json(store.read(cid))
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
                    return self._send_file(store.root / "exports" / cid / filename, download_name=filename)
            if re.fullmatch(r"video/[^/]+|thumb/[\w.-]+\.jpg", resource):
                # Preserve range requests, clip lookup and existing thumbnail caching.
                return super().do_GET()
            return self._send_json({"error": "找不到资源"}, 404)

        def do_POST(self):
            self.close_connection = True
            path = unquote(urlparse(self.path).path)
            match = re.fullmatch(r"/api/cases/([^/]+)/(annotation|export)", path)
            if not self.local_request():
                return self._send_json({"error": "仅可从本机保存"}, 403)
            if not match or match[1] not in registry.cases:
                return self._send_json({"error": "找不到病例"}, 404)
            if self.headers.get_content_type() != "application/json":
                return self._send_json({"error": "需要 JSON 数据"}, 415)
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= MAX_BODY:
                    return self._send_json({"error": "标注大小超出限制"}, 413)
                data = json.loads(self.rfile.read(length))
                if match[2] == "export":
                    return self._send_json({"ok": True, **store.export(match[1], data)})
                saved = store.save(match[1], data)
            except flow.Conflict as exc:
                return self._send_json({"error": str(exc)}, 409)
            except (KeyError, TypeError, AttributeError, OverflowError, RecursionError):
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
                        help="本机标注存储目录；若指定 --annotator 且未显式指定此项，则自动隔离至 guided_annotations/annotators/<id>/")
    parser.add_argument("--annotator", type=str, default="",
                        help="当前盲标专家账号标识（如 dr_zhang），自动隔离该专家标注目录并写入 annotator_id，便于后续接入登录系统与多人 κ 评测")
    parser.add_argument("--import-dir", type=Path, help="只在首次载入时读取原版标注")
    parser.add_argument("--presets", type=Path, help="经过核实的病例编号到术式包编号的 JSON 对照表")
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    registry = server.CaseRegistry([args.data_root.expanduser().resolve()])
    if not registry.cases:
        parser.error("目录下没有病例视频")
    annotator_id = (args.annotator or "").strip()
    storage_dir = args.annotations_dir or (
        DEFAULT_STORAGE / "annotators" / annotator_id if annotator_id else DEFAULT_STORAGE
    )
    store = GuideStore(registry, storage_dir, args.import_dir,
                       read_json(args.presets) if args.presets else {},
                       annotator_id=annotator_id)
    with server.ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(store)) as httpd:
        who = f"（专家：{annotator_id}，目录：{store.root}）" if annotator_id else ""
        print(f"引导标注已加载 {len(registry.cases)} 例{who}，请打开 http://127.0.0.1:{httpd.server_port}/", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
