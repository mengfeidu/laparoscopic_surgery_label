"""Local, revision-aware review of immutable model predictions."""
import csv
from datetime import datetime, timezone
import io
import json
import math
import re
import threading
from uuid import uuid4

if __package__:
    from . import guided_flow as flow, server
else:
    import guided_flow as flow
    import server

LAYERS = ("L1", "L2", "L3")
VERDICTS = ("correct", "partial", "incorrect", "unobservable")
SPEC_PATH = server.STUDIO_DIR.parent / "benchmark" / "schemas" / "cholect50_spec.json"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def text(value, limit, required=False):
    flow.check(isinstance(value, str) and len(value.strip()) <= limit, "文字格式无效或超出长度限制")
    value = value.strip()
    flow.check(not required or bool(value), "请填写评审意见")
    return value


def prediction_label(layer, row, spec):
    def first(*keys):
        return next((str(row[k]) for k in keys if row.get(k) is not None and row[k] != ""), "")

    if layer == "L1":
        phase = spec["categories"]["phase"].get(str(row.get("phase_id")), {}) if spec else {}
        return (first("phase_name_zh") or phase.get("name_zh") or
                first("standard_phase_code", "phase_id") or "未给出阶段名称")
    if layer == "L2":
        return " · ".join(filter(None, (first("preset_label_zh", "event_type_zh", "label_zh",
                                              "event_code", "type_id"), first("target_zh")))) or "未给出事件类型"
    values = [first("instrument", "instrument_code"), first("verb", "action_code"),
              first("target", "direct_target_code", "direct_target")]
    if spec and not all(values):
        tid = row.get("triplet_id")
        if tid == -1 and not any(values):
            return "无操作"
        triplet = spec["triplets"].get(tid, {}) if type(tid) is int else {}
        values = [value or spec["categories"][field].get(str(triplet.get(field + "_id",
                                                                        row.get(field + "_id"))), "")
                  for field, value in zip(("instrument", "verb", "target"), values)]
    return " · ".join(value or "未提供" for value in values) if any(values) else (
        f"三元组 ID {row['triplet_id']}" if "triplet_id" in row else "未给出三元组")


def normalize_prediction(pred, meta, spec=None):
    by_id = {v["video_id"]: v for v in meta["videos"]}
    scope = pred.get("target_videos")
    if scope is None or scope == []:
        scope = list(by_id)
    flow.check(isinstance(scope, list) and all(isinstance(vid, str) and vid in by_id for vid in scope),
               "预测覆盖范围包含未知的视频分片，请核对分片编号")
    cid = meta["case_id"]
    items = []
    for layer, key in zip(LAYERS, ("phases", "key_events", "actions")):
        rows = pred.get(key, [])
        flow.check(isinstance(rows, list), f"{cid} 的 {key} 必须是数组")
        for i, row in enumerate(rows, 1):
            try:
                flow.check(isinstance(row, dict), "条目必须是对象")
                vid = row.get("video_id")
                flow.check(isinstance(vid, str) and vid in scope, "分片不在本病例的预测覆盖范围")
                video = by_id[vid]
                use_sec = layer == "L2" or (layer == "L3" and "start_sec" not in row and "end_sec" not in row)
                start = row.get("sec" if use_sec else "start_sec")
                end = None if use_sec else row.get("end_sec")
                duration = video["duration_sec"]
                flow.check(flow.number(start) and 0 <= start <= duration, "起点或事件时刻超出分片范围")
                if layer == "L3" and use_sec:
                    start = math.floor(start)
                    end = min(start + 1, duration)
                if layer != "L2":
                    flow.check(flow.number(end) and start < end <= duration, "结束时刻无效或超出分片范围")
                items.append({
                    "id": f"{cid}:{layer}:{i}", "case_id": cid, "layer": layer, "video_id": vid,
                    "start_sec": start, "end_sec": end,
                    "label": prediction_label(layer, row, spec), "prediction": row,
                })
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{cid} / {key} 第 {i} 条：{exc}") from exc
    order = {vid: i for i, vid in enumerate(by_id)}
    items.sort(key=lambda item: (order[item["video_id"]], item["start_sec"], item["layer"]))
    return {
        "case_id": cid, "display_name": meta["display_name"],
        "model_name": text(pred.get("model_name", ""), 250) or "未注明",
        "signature": meta["signature"],
        "videos": [{"video_id": v["video_id"], "duration_sec": v["duration_sec"]}
                   for v in meta["videos"] if v["video_id"] in scope],
        "items": items,
    }


def score_batch(batch):
    models = {case["model_name"] for case in batch["cases"]}
    batch_model = next(iter(models)) if len(models) == 1 else ""

    def line(case, layer, items, omissions):
        counts = dict.fromkeys(VERDICTS, 0)
        for item in items:
            decision = batch["decisions"].get(item["id"])
            if decision:
                counts[decision["verdict"]] += 1
        reviewed = sum(counts.values())
        scorable = reviewed - counts["unobservable"]
        return dict(batch_id=batch["id"], reviewer_id=batch["reviewer_id"],
                    case_id=case["case_id"] if case else "",
                    model_name=case["model_name"] if case else batch_model,
                    layer=layer, total=len(items), reviewed=reviewed,
                    pending=len(items) - reviewed, scorable=scorable, **counts,
                    omissions=len(omissions),
                    accuracy_pct=round(100 * counts["correct"] / scorable, 2) if scorable else None,
                    coverage_pct=round(100 * reviewed / len(items), 2) if items else None)

    groups = []
    omissions = list(batch["omissions"].values())
    items = [item for case in batch["cases"] for item in case["items"]]
    for case in [None, *batch["cases"]]:
        cid = case["case_id"] if case else ""
        case_items = case["items"] if case else items
        case_omissions = [item for item in omissions if not cid or item["case_id"] == cid]
        for layer in ("all", *LAYERS):
            groups.append(line(case, layer,
                               [item for item in case_items if layer == "all" or item["layer"] == layer],
                               [item for item in case_omissions if layer == "all" or item["layer"] == layer]))
    return groups


def score_csv(batch):
    out = io.StringIO(newline="")
    rows = score_batch(batch)
    writer = csv.DictWriter(out, fieldnames=list(rows[0]))
    writer.writeheader()
    for row in rows:
        # Preserve text IDs when spreadsheet apps interpret imported CSV cells.
        for key in ("case_id", "model_name", "reviewer_id"):
            value = row[key]
            if value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@")):
                row[key] = "'" + value
        writer.writerow(row)
    return out.getvalue().encode("utf-8-sig")


class ReviewStore:
    def __init__(self, registry, root, reviewer_id=""):
        self.registry = registry
        self.root = root
        self.reviewer_id = reviewer_id
        self.lock = threading.Lock()

    def path(self, batch_id):
        if not isinstance(batch_id, str) or not re.fullmatch(r"[a-f0-9]{32}", batch_id):
            raise KeyError(batch_id)
        return self.root / (batch_id + ".json")

    def read(self, batch_id):
        path = self.path(batch_id)
        if not path.is_file():
            raise KeyError(batch_id)
        return json.loads(path.read_text(encoding="utf-8"))

    def list(self):
        summaries = []
        for path in self.root.glob("*.json"):
            if re.fullmatch(r"[a-f0-9]{32}", path.stem):
                b = self.read(path.stem)
                summaries.append(dict(id=b["id"], title=b["title"], updated_at=b["updated_at"],
                                      cases=len(b["cases"])))
        return sorted(summaries, key=lambda b: b["updated_at"], reverse=True)

    def create(self, data):
        predictions = data.get("predictions")
        flow.check(isinstance(predictions, list) and 1 <= len(predictions) <= 100, "每批请导入 1–100 份预测")
        title = text(data.get("title", ""), 100) or "模型标注审核"
        cases = []
        seen = set()
        spec = None
        for pred in predictions:
            flow.check(isinstance(pred, dict), "预测必须是 JSON 对象")
            cid = pred.get("case_id")
            flow.check(isinstance(cid, str) and cid in self.registry.cases,
                       f"未知病例：{cid!s}，请先加载相应视频")
            flow.check(cid not in seen, f"病例 {cid} 重复；不同模型的结果请分别建批")
            flow.check(any(k in pred for k in ("phases", "key_events", "actions")),
                       f"{cid} 缺少 phases / key_events / actions")
            is_c50 = pred.get("benchmark_mode") == "cholect50" or cid == "cholect50"
            if is_c50 and spec is None:
                spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
                spec["triplets"] = {item["triplet_id"]: item for item in spec["triplets"]}
            meta = self.registry.get_case_meta(cid)
            flow.check(meta["signature"] == self.registry.video_signature(cid),
                       f"{cid} 的视频已更换，请重启工作台后重新导入")
            cases.append(normalize_prediction(pred, meta, spec if is_c50 else None))
            seen.add(cid)
        batch = dict(id=uuid4().hex, version=1, revision=0, title=title, reviewer_id=self.reviewer_id,
                     created_at=now(), updated_at=now(), cases=cases, decisions={}, omissions={}, case_notes={})
        server.save_json_atomic(self.path(batch["id"]), batch)
        return batch

    def update(self, batch_id, data):
        with self.lock:
            batch = self.read(batch_id)
            if type(data.get("revision")) is not int or data["revision"] != batch["revision"]:
                raise flow.Conflict("其他页面已更新审核，请重新载入后再提交。")
            case = next((case for case in batch["cases"] if case["case_id"] == data.get("case_id")), None)
            flow.check(case is not None, "病例不在本批次")
            cid = case["case_id"]
            try:
                signature = self.registry.video_signature(cid)
            except (KeyError, FileNotFoundError):
                signature = None
            flow.check(case["signature"] == signature, "本病例的视频已更换或移除，不能继续审核")
            action = data.get("action")
            if action == "decision":
                item_id = data.get("item_id")
                flow.check(any(item["id"] == item_id for item in case["items"]), "预测条目不在本病例")
                verdict = data.get("verdict")
                flow.check(verdict in VERDICTS, "无效的审核判断")
                note = text(data.get("note", ""), 2000, required=verdict in ("partial", "incorrect"))
                batch["decisions"][item_id] = dict(verdict=verdict, note=note, reviewed_at=now())
            elif action == "omission":
                vid, start, end = data.get("video_id"), data.get("sec"), data.get("end_sec")
                video = next((v for v in case["videos"] if v["video_id"] == vid), None)
                layer = data.get("layer")
                flow.check(layer in LAYERS, "请选择漏标层级")
                flow.check(video and flow.number(start) and 0 <= start <= video["duration_sec"],
                           "漏标时刻无效或不在预测覆盖范围")
                flow.check(end is None or (layer != "L2" and flow.number(end)
                                           and start < end <= video["duration_sec"]), "漏标结束时刻无效")
                oid = uuid4().hex
                batch["omissions"][oid] = dict(id=oid, case_id=cid, layer=layer, video_id=vid,
                                               sec=start, end_sec=end,
                                               note=text(data.get("note", ""), 2000, required=True), recorded_at=now())
            elif action == "delete_omission":
                oid = data.get("omission_id")
                flow.check(isinstance(oid, str) and batch["omissions"].get(oid, {}).get("case_id") == cid,
                           "漏标记录不在本病例")
                del batch["omissions"][oid]
            elif action == "case_note":
                batch["case_notes"][cid] = dict(note=text(data.get("note", ""), 2000), reviewed_at=now())
            else:
                raise ValueError("未知审核操作")
            batch.update(revision=batch["revision"] + 1, updated_at=now())
            server.save_json_atomic(self.path(batch_id), batch)
            return batch


def report(batch):
    return {**batch, "scores": score_batch(batch), "scoring": {
        "accuracy_pct": "100 * correct / (correct + partial + incorrect); null when no scorable decisions",
        "coverage_pct": "100 * reviewed / total prediction items; includes unobservable; null when total is zero",
        "omissions": "Manually recorded omissions, counted separately; not a recall estimate",
    }}
