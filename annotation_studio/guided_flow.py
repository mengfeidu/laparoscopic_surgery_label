"""Guided L1 and procedure transitions with a shared document for the full editor."""
from copy import deepcopy
from datetime import datetime
import math
import re

if __package__:
    from . import server
else:
    import server

GENERIC = "generic_laparoscopy"
OUTSIDE = "P0_out_of_body"
OTHER = "P99_other_surgical"
PACKS_PAYLOAD = server.get_all_packs()
PACKS = PACKS_PAYLOAD["packs"]
DIFFICULTY_SCALES = PACKS_PAYLOAD.get("clinical_difficulty_scales", {})
VALID_SCOPE_MODES = ("", "2D", "3D", "unknown")
VALID_BAILOUT_MODES = ("", "none", "bailout_modified", "converted_open")
ANNOTATOR_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
TITLES = {
    "hospital_lc": "腹腔镜胆囊切除术（纯 LC）",
    "lc_lcbde": "腹腔镜胆囊切除＋胆总管探查取石＋T 管引流",
    "appendectomy": "腹腔镜阑尾切除术",
    "hernia_repair": "腹腔镜腹股沟疝修补术（TAPP / TEP）",
    "hepatectomy": "腹腔镜肝切除术",
    "splenectomy": "腹腔镜脾切除术",
    "gastrectomy_v04": "胃癌根治术",
    "colorectal_v04": "结直肠癌手术",
    "nephrectomy": "腹腔镜肾切除 / 肾部分切除术",
    "hysterectomy": "腹腔镜全子宫切除术",
    GENERIC: "其他术式（填写名称）",
}
VERSION = 2
PHASES = {p["code"]: p for p in PACKS[GENERIC]["phases"]}
SIMPLE_NAMES = {
    "U_P01_access_exploration": "入路探查",
    "U_P02_adhesiolysis_exposure": "松解显露",
    "U_P08_intraop_hemostasis_cleaning": "止血冲洗",
    "U_P07_hemostasis_drain_closure": "复查关腹",
    OTHER: "其他操作",
    OUTSIDE: "体外 / 不可辨",
}


def scale_for_pack(pack_id):
    for scale in DIFFICULTY_SCALES.values():
        if pack_id in scale.get("procedures", []):
            return scale
    return None


def ui_packs():
    """Expose only the vocabulary used in this pass and keep stable, complete codes."""
    order = [key for key in TITLES if key in PACKS]
    order.extend(key for key in PACKS if key not in order)
    result = {}
    for key in order:
        item = {"title": TITLES.get(key, PACKS[key]["name_zh"])}
        scale = scale_for_pack(key)
        if scale:
            item["difficulty_scale"] = scale
        result[key] = item
    hints = {OTHER: "独立的特殊操作，或当前列表中没有的操作。",
             OUTSIDE: "镜头在体外或画面完全不可辨。术野清晰的短暂等待仍归当前阶段。"}
    result[GENERIC]["phases"] = [
        {"code": p["code"], "title": SIMPLE_NAMES.get(p["code"], re.sub(r"^\S+\s+", "", p["short_zh"])),
         "name": p["name_zh"], "color": p["color"], "hint": hints.get(p["code"], p.get("definition_zh", ""))}
        for p in PHASES.values()
    ]
    return result


class Conflict(Exception):
    """Another tab saved this case after it was read."""


def check(condition, message):
    if not condition:
        raise ValueError(message)


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def validate_phases(phases, duration, require_label=False, legacy=None):
    check(isinstance(phases, list) and 1 <= len(phases) <= 10000, "需要至少一个有效片段")
    ids = set()
    last = 0.0
    for index, phase in enumerate(phases, 1):
        check(isinstance(phase, dict), "片段数据无效")
        pid = phase.get("id")
        check(isinstance(pid, str) and re.fullmatch(r"[a-zA-Z0-9._:-]{1,120}", pid)
              and pid not in ids and pid not in ("__proto__", "prototype", "constructor"), "片段编号无效或重复")
        ids.add(pid)
        start, end = phase.get("start_sec"), phase.get("end_sec")
        check(number(start) and number(end) and start == last and start < end,
              f"第 {index} 段的时间有空隙、重叠或顺序错误")
        last = end
        code = phase.get("standard_phase_code", "")
        pending = phase.get("rough_pending", False)
        check(isinstance(code, str) and (not code or code in PHASES or (legacy or {}).get(pid) == code),
              f"第 {index} 段请选择通用阶段")
        check(type(pending) is bool and not (code and pending), "待确认状态与阶段选择冲突")
        if require_label:
            check(code or pending, f"第 {index} 段尚未选阶段")
    check(abs(last - duration) <= 0.001, "片段未覆盖整个视频")


def set_generic_l1(ann, duration):
    """Use generic options for every new edit, leaving imported legacy labels intact."""
    g = ann["guide"]
    legacy = {p["id"]: p["standard_phase_code"] for p in ann["phases"]
              if p.get("standard_phase_code") and p["standard_phase_code"] not in PHASES}
    if legacy:
        g["legacy_codes"] = legacy
    validate_phases(ann["phases"], duration, legacy=legacy)
    # pack_id describes the vocabulary of the timeline. Actual procedure data lives in L0.
    ann["pack_id"] = GENERIC


def set_procedure_id(l0, pack_id):
    l0.update(procedure_pack_id=pack_id, procedure_code=PACKS[pack_id]["procedure_code"])


def normalize_clinical_context(raw, target_pack_id=""):
    """Validate optional video-level difficulty & imaging context (Parkland/Gomes/2D-3D/Bailout)."""
    if not raw:
        return {}
    check(isinstance(raw, dict), "临床背景格式无效")
    out = {}
    scale = scale_for_pack(target_pack_id) if target_pack_id else None
    grade = str(raw.get("severity_grade") or "").strip()
    if scale and grade:
        valid_codes = {opt["code"] for opt in scale["options"] if opt["code"]}
        check(grade in valid_codes, "术中难度分级选项无效")
        out["severity_scale"] = scale["scale_id"]
        out["severity_grade"] = grade
    if target_pack_id == "appendectomy" and raw.get("preexisting_perforation") is True:
        out["preexisting_perforation"] = True
    scope = str(raw.get("scope_mode") or "").strip()
    check(scope in VALID_SCOPE_MODES, "镜种选项无效")
    if scope:
        out["scope_mode"] = scope
    bailout = str(raw.get("bailout_conversion") or "").strip()
    check(bailout in VALID_BAILOUT_MODES, "中转/改术式选项无效")
    if bailout:
        out["bailout_conversion"] = bailout
    return out


def seed(meta, previous=None, preset=None, annotator_id=""):
    """A trusted procedure may prefill L0, but must never select the L1 vocabulary."""
    default = server.build_default_annotation(meta)
    ann = deepcopy(previous or default)
    check(ann["case_id"] == meta["case_id"], "旧稿与病例编号不符")
    check(not annotator_id or bool(ANNOTATOR_RE.fullmatch(annotator_id)), "标注专家账号标识无效")
    l0 = ann["l0_metadata"]
    if annotator_id:
        l0["annotator_id"] = annotator_id
        if not l0.get("annotator_name"):
            l0["annotator_name"] = annotator_id
    verified = l0.get("procedure_verified_by_expert") is True and bool(l0.get("procedure_name_zh"))
    check(preset is None or preset in PACKS, "术式预设不存在")
    target = (l0.get("procedure_pack_id") or ann["pack_id"]) if verified else (preset or "")
    check(not target or target in PACKS, "术式不存在")
    if verified:
        set_procedure_id(l0, target)
    else:
        # Ignore the full studio's sample LC+LCBDE defaults on a fresh case.
        for field, blank in (("procedure_name_zh", ""), ("procedure_modules", []), ("trocar_layout", "")):
            if l0.get(field) == default["l0_metadata"][field]:
                l0[field] = blank
        l0["procedure_verified_by_expert"] = False
    if not any(p.get("standard_phase_code") for p in ann["phases"]):
        for phase in ann["phases"]:
            phase["review_status"] = "flagged"
    ann["guide"] = {
        "version": VERSION, "revision": 0, "step": "coarse",
        "annotator_id": annotator_id or str(l0.get("annotator_id") or ""),
        "preset_pack_id": target, "preset_source": "verified" if verified else "preset" if preset else "unknown",
        "position": 0, "watched": [], "watch_confirmed": False,
        "target_pack_id": target, "deferred": False,
        "custom_name": l0.get("procedure_name_zh", "") if target == GENERIC else "",
        "module_text": "、".join(l0.get("procedure_modules", [])) if target else "",
        "clinical_context": deepcopy(l0.get("clinical_context") or {}),
    }
    set_generic_l1(ann, meta["total_duration_sec"])
    return ann


def migrate(current, duration):
    """Restore L1 before the old procedure-specific conversion, never guess a label."""
    ann = deepcopy(current)
    g = ann["guide"]
    if g["version"] == VERSION:
        return ann
    check(g["version"] == 1, "无法识别此版本的引导标注")
    original = g.pop("source_phases", None)
    source = g.pop("source_pack_id", ann["pack_id"])
    l0 = ann["l0_metadata"]
    if g["step"] == "done":
        if original:
            ann["phases"] = original
        set_procedure_id(l0, g["target_pack_id"] or ann["pack_id"])
    elif l0.get("procedure_verified_by_expert") and source in PACKS:
        set_procedure_id(l0, source)
    g["preset_pack_id"] = source if g["preset_source"] in ("preset", "verified") else ""
    g.pop("source_l0", None)
    g.pop("choices", None)
    g.update(version=VERSION, revision=g["revision"] + 1)
    set_generic_l1(ann, duration)
    return ann


def update_playback(g, incoming, duration):
    pos, watched = incoming.get("position"), incoming.get("watched")
    check(number(pos) and 0 <= pos <= duration + 0.001, "播放位置无效")
    check(isinstance(watched, list) and len(watched) <= 10000, "播放记录无效")
    last = 0
    for pair in watched:
        check(isinstance(pair, list) and len(pair) == 2 and all(number(t) for t in pair)
              and last <= pair[0] < pair[1] <= duration + 0.001, "播放记录范围无效")
        last = pair[1]
    g.update(position=min(duration, pos), watched=watched)


def update_phases(ann, data, duration, advancing):
    phases = deepcopy(data["phases"])
    validate_phases(phases, duration, require_label=advancing, legacy=ann["guide"].get("legacy_codes"))
    previous = {p["id"]: p for p in ann["phases"]}
    for phase in phases:
        code = phase["standard_phase_code"]
        old = previous.get(phase["id"])
        if old is not None and code == old.get("standard_phase_code"):
            phase["phase_name_zh"] = old.get("phase_name_zh", "")
            phase["review_status"] = old.get("review_status", "flagged")
        elif not code or code in PHASES:
            phase["phase_name_zh"] = PHASES[code]["name_zh"] if code else ""
            phase["review_status"] = "flagged"
        phase["is_non_surgical"] = code == OUTSIDE
    ann["phases"] = phases


def update_procedure_draft(g, inc):
    target = inc["target_pack_id"]
    check(isinstance(target, str) and (not target or target in PACKS), "术式不存在")
    for field, limit in (("custom_name", 100), ("module_text", 500)):
        check(isinstance(inc[field], str) and len(inc[field]) <= limit, "术式或模块文字过长")
        g[field] = inc[field]
    check(type(inc["deferred"]) is bool, "暂存状态无效")
    if "clinical_context" in inc:
        g["clinical_context"] = normalize_clinical_context(inc.get("clinical_context"), target)
    g.update(target_pack_id=target, deferred=inc["deferred"])


def finalize(ann):
    """Confirm L0 only. The timeline was committed when the user finished L1."""
    g, l0 = ann["guide"], ann["l0_metadata"]
    target = g["target_pack_id"]
    check(target in PACKS, "请选择实际术式")
    if target == GENERIC:
        title = g["custom_name"].strip()
    elif l0.get("procedure_verified_by_expert") and l0.get("procedure_pack_id") == target:
        title = l0["procedure_name_zh"]
    else:
        title = TITLES.get(target, PACKS[target]["name_zh"])
    check(title, "请填写实际术式名称")
    modules = [s.strip() for s in re.split(r"[、，,；;\n]", g["module_text"]) if s.strip()]
    if target != l0.get("procedure_pack_id"):
        g["fine_pack_id"] = target
    set_procedure_id(l0, target)
    ctx = normalize_clinical_context(g.get("clinical_context"), target)
    g["clinical_context"] = ctx
    l0.update(procedure_name_zh=title, procedure_verified_by_expert=True,
              procedure_modules=list(dict.fromkeys(modules)),
              clinical_context=ctx)
    g.update(step="done", deferred=False, confirmed_at=datetime.now().isoformat(timespec="seconds"))


def update_fine(ann, data, duration):
    """Accept the full studio's edits without changing the L1 vocabulary or case identity."""
    g, edits = ann["guide"], data["edits"]
    check(g["step"] == "done" and ann["l0_metadata"].get("procedure_verified_by_expert"),
          "请先完成粗标并确认本例术式")
    check(edits["pack_id"] in PACKS, "精标模板不存在")
    check(number(data["position"]) and 0 <= data["position"] <= duration + .2, "播放位置无效")
    g["fine_pack_id"] = edits["pack_id"]
    g["fine_position"] = min(duration, data["position"])
    if "l2_confirmed" in edits:
        check(type(edits["l2_confirmed"]) is bool, "L2 完成状态无效")
        ann["l2_confirmed"] = edits["l2_confirmed"]
    phases = deepcopy(edits["phases"])
    if phases != ann["phases"]:
        for phase in phases:
            if phase.get("standard_phase_code") and phase.get("rough_pending"):
                phase["rough_pending"] = False
        validate_phases(phases, duration, legacy=g.get("legacy_codes"))
        ann["phases"] = phases
    for name in ("key_events", "l3_focus_windows", "l3_actions"):
        records = edits[name]
        check(isinstance(records, list), "精标记录格式无效")
        for record in records:
            check(isinstance(record, dict) and record.get("id"), "缺少记录编号")
            if name == "key_events":
                check(number(record["sec"]) and 0 <= record["sec"] <= duration + .2, "事件时间超出视频")
            else:
                start, end = record["start_sec"], record["end_sec"]
                check(number(start) and number(end) and 0 <= start < end <= duration + .2, "动作区间无效")
        ann[name] = deepcopy(records)
    # The template dropdown affects L2 options and L3 ordering only. Explicit L0
    # metadata edits are handled by the existing case information dialog.
    l0, incoming = ann["l0_metadata"], edits["l0_metadata"]
    if l0 != incoming:
        for key in ("annotator_id", "annotator_name", "center_id", "device_type", "trajectory_source",
                    "pipeline_predicted_procedure", "annotation_source", "trocar_layout",
                    "anatomical_variants", "video_quality_note", "procedure_modules", "procedure_name_zh",
                    "clinical_context"):
            if key in incoming:
                l0[key] = deepcopy(incoming[key])
        g["module_text"] = "、".join(l0.get("procedure_modules", []))
        if g["target_pack_id"] == GENERIC:
            g["custom_name"] = l0.get("procedure_name_zh", "")


def apply_edit(current, data, duration):
    """Return a new document. Invalid transitions never mutate the last saved document."""
    check(isinstance(data, dict) and data.get("case_id") == current["case_id"], "病例编号不一致")
    ann = deepcopy(current)
    g = ann["guide"]
    step, action = g["step"], data["action"]
    if data["guide"].get("version") != VERSION:
        raise Conflict("标注工作台已更新，请先下载本页草稿，再重新载入。")
    if data.get("revision") != g["revision"] or data["guide"]["step"] != step:
        raise Conflict("其他页面已更新这个病例。请先下载本页草稿，再重新载入。")
    valid = {"coarse": ("save", "advance"), "confirm": ("save", "back", "confirm"), "done": ("save", "reopen", "edit_coarse", "fine")}
    check(action in valid[step], "当前步骤无法执行这一操作")
    if action == "fine":
        update_fine(ann, data, duration)
    else:
        update_playback(g, data["guide"], duration)
    if step == "coarse":
        update_phases(ann, data, duration, action == "advance")
    elif step == "confirm":
        update_procedure_draft(g, data["guide"])
    if action == "advance":
        covered = sum(b - a for a, b in g["watched"])
        explicit = data.get("reviewAcknowledged") is True
        check(covered >= duration - 0.25 or explicit or g["watch_confirmed"], "尚有未播放区间，请回看或确认已审阅")
        g.update(step="confirm", watch_confirmed=g["watch_confirmed"] or explicit)
    elif action in ("back", "edit_coarse"):
        g.update(step="coarse", deferred=False)
    elif action == "confirm":
        finalize(ann)
    elif action == "reopen":
        # The last confirmed L0 persists until its replacement is explicitly saved.
        g["step"] = "confirm"
    token = data.get("token", "")
    check(isinstance(token, str) and len(token) <= 100, "保存标识无效")
    g["last_token"] = token
    g["revision"] += 1
    ann["updated_at"] = datetime.now().isoformat(timespec="seconds")
    return ann
