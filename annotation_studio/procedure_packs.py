"""Universal Laparoscopic Core + Dynamic Single-Source-of-Truth Procedure Pack Loader.

All procedure packs are loaded dynamically at runtime from:
    benchmark/schemas/procedure_packs/*.json

This ensures Annotation Studio, general_surgical_engine.py, build_rubric.py, and evaluate.py
share a single source of truth. Adding any new laparoscopic procedure only requires dropping
a declarative JSON file into benchmark/schemas/procedure_packs/ (or immediately labeling with
`generic_laparoscopy` fallback pack) with ZERO code edits.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROCEDURE_PACKS_DIR = PROJECT_ROOT / "benchmark" / "schemas" / "procedure_packs"

# Auto-assigned color palette for any future JSON pack that omits studio_meta.phase_ui
DEFAULT_PHASE_PALETTE: list[str] = [
    "#38bdf8",
    "#818cf8",
    "#c084fc",
    "#f43f5e",
    "#f59e0b",
    "#ec4899",
    "#06b6d4",
    "#3b82f6",
    "#22c55e",
    "#a855f7",
    "#ef4444",
    "#14b8a6",
    "#64748b",
]


# Universal intracorporeal fallback for unlisted / unexpected / ancillary surgical segments.
COMMON_OTHER_SURGICAL_PHASE: dict[str, Any] = {
    "code": "P99_other_surgical",
    "name_zh": "其他腹腔内操作 / 特殊与意外处理",
    "short_zh": "P99 其他/特殊操作",
    "color": "#64748b",
    "is_non_surgical": False,
    "is_fallback": True,
    "definition_zh": "腹腔内可见但不在本术式主干阶段中的操作：如胆囊穿刺抽液减压、术中胆道造影(IOC)/腹腔镜超声/ICG荧光、附带病灶处理/活检、意外脏器损伤应急修补、长时间等待/换孔或中转开腹准备（选中后请在下方「阶段细化名」写清具体内容）。",
    "recommended_anatomy": ["靶器官", "腹膜", "邻近肠管", "粘连带"],
    "recommended_instruments": ["无损伤抓钳", "冲洗吸引管", "单极电钩", "持针器"],
    "recommended_findings": ["胆囊穿刺减压", "术中造影/超声", "附带操作/活检", "术中意外修补", "中转开腹准备"],
    "hallucination_traps": ["仅写明画面真实可见的特殊操作，勿硬套主干阶段动作"],
}


# Strictly narrowed to extracorporeal / privacy / unreadable frames only.
# Intracorporeal idle waiting stays inside its surgical phase (with optional `has_idle_wait`).
COMMON_NON_SURGICAL_PHASE: dict[str, Any] = {
    "code": "P0_out_of_body",
    "name_zh": "镜头体外 / 擦镜模糊 / 纯黑隐私",
    "short_zh": "P0 体外/隐私",
    "color": "#475569",
    "is_non_surgical": True,
    "definition_zh": "仅限镜头拔出体外（无菌单/手术室画面）、擦拭镜头致画面完全不可辨或纯黑隐私帧；腹腔内清晰可见但暂时静止等待的画面归入对应手术阶段（或超长独立等待归入 P99），不标 P0。",
    "recommended_anatomy": ["非腹腔术野"],
    "recommended_instruments": ["腹腔镜镜头"],
    "recommended_findings": ["镜头拔出体外", "镜头起雾/擦镜完全不可辨", "纯黑隐私画面"],
    "hallucination_traps": ["此时段镜头在体外或画面不可辨，严禁捏造任何腹腔内解剖或离断动作"],
}


L1_RELATION_VERBS_ZH: list[str] = [
    "游离/解剖",
    "牵拉显露",
    "夹闭",
    "电凝/凝闭",
    "剪断/离断",
    "切开",
    "剥离切除",
    "压迫止血",
    "冲洗吸引",
    "阻断/开放血流",
    "探查取石",
    "置入",
    "缝合打结",
    "击发吻合",
    "装袋",
    "取出体外",
    "复查确认",
]


# 14 Universal State-Transition & Milestone L2 Key Events (V2 Ontology, Astra-reviewed)
# Grouped into 4 clean clinical families:
#   - safety_control  : safety prerequisites, critical structure securing/transection, stapling, occlusion
#   - milestone       : specimen detachment, defect/stump closure, anastomosis completion
#   - risk_verify     : bleeding, adverse events, incident control/repair, clinical verification checks
#   - specimen_device : specimen packaging/extraction, critical device/material final positioning
UNIVERSAL_L2_KEY_EVENTS: list[dict[str, Any]] = [
    # A. 安全前提与关键结构控制 (5)
    {"id": "safety_checkpoint", "category": "safety_control", "group_zh": "安全前提与控制", "label_zh": "安全前提确认", "color": "#0d9488", "hint": "首次满足预设安全判据的明确证据时刻（如 CVS 达成、输尿管/主干血管保护性辨认）"},
    {"id": "structure_secured", "category": "safety_control", "group_zh": "安全前提与控制", "label_zh": "关键结构控制", "color": "#db2777", "hint": "重要血管/管道/蒂部完成施夹、Endoloop套扎、缝扎或能量闭合瞬间（高危段逐枚，常规段可填 count）"},
    {"id": "structure_transected", "category": "safety_control", "group_zh": "安全前提与控制", "label_zh": "关键结构离断", "color": "#e11d48", "hint": "重要血管、胆管、阑尾、肠管或组织蒂最后可见组织连接中断瞬间"},
    {"id": "stapler_fired", "category": "safety_control", "group_zh": "安全前提与控制", "label_zh": "吻合器击发", "color": "#c026d3", "hint": "直线/管型切割吻合器单次有效击发完成瞬间（同步完成离断或吻合时可勾选连带结果）"},
    {"id": "occlusion_changed", "category": "safety_control", "group_zh": "安全前提与控制", "label_zh": "临时阻断/开放", "color": "#0284c7", "hint": "第一肝门 Pringle 阻断带或肾动脉 Bulldog 夹闭合（阻断开始）或松开（阻断解除）瞬间"},
    # B. 切除与重建里程碑 (3)
    {"id": "specimen_detached", "category": "milestone", "group_zh": "切除与重建里程碑", "label_zh": "标本完全离体", "color": "#d97706", "hint": "目标器官或肿瘤与患者组织的最后连接完全分离，切除任务达成瞬间"},
    {"id": "closure_completed", "category": "milestone", "group_zh": "切除与重建里程碑", "label_zh": "残端/缺损关闭完成", "color": "#16a34a", "hint": "胆总管切口、阴道残端、肾实质、TAPP 腹膜或吻合共同开口最后有效闭合对合瞬间"},
    {"id": "anastomosis_completed", "category": "milestone", "group_zh": "切除与重建里程碑", "label_zh": "吻合构建完成", "color": "#15803d", "hint": "指定消化道或管腔吻合口完成全部构建步骤（含共同开口关闭）瞬间"},
    # C. 风险异常与检查验证 (4)
    {"id": "bleeding_onset", "category": "risk_verify", "group_zh": "风险异常与验证", "label_zh": "新发活动性出血", "color": "#dc2626", "hint": "可见新发新鲜持续性活动出血/喷血起始时刻（可生成 episode_id 供止血配对）"},
    {"id": "adverse_event_detected", "category": "risk_verify", "group_zh": "风险异常与验证", "label_zh": "异常/损伤发现", "color": "#ca8a04", "hint": "首次发现意外穿孔、胆汁/肠液/结石溢出、热损伤、夹子滑脱或吻合器异常瞬间"},
    {"id": "incident_controlled", "category": "risk_verify", "group_zh": "风险异常与验证", "label_zh": "止血/异常控制完成", "color": "#ea580c", "hint": "去除遮挡后明确观察到出血停止或意外损伤修复完成时刻（建议关联同一 episode_id）"},
    {"id": "verification_result", "category": "risk_verify", "group_zh": "风险异常与验证", "label_zh": "检查与验证结果", "color": "#2563eb", "hint": "气密/注水试漏、ICG灌注、ICG胆道显影、IOC/术中超声或胆道镜无残石复查获得明确结果瞬间"},
    # D. 标本与重要材料状态 (2)
    {"id": "specimen_status_changed", "category": "specimen_device", "group_zh": "标本与材料状态", "label_zh": "标本入袋/取出", "color": "#7c3aed", "hint": "标本最后部分完全进入取物袋（packed）或确认经戳孔取出体外（extracted，未拍到选不可观察）"},
    {"id": "device_positioned", "category": "specimen_device", "group_zh": "标本与材料状态", "label_zh": "重要材料最终就位", "color": "#0f766e", "hint": "腹腔引流管、T型管、疝补片或管腔支架最终展开/放置就位瞬间"},
]


# Lossless backward-compatibility mapping for legacy V1 L2 event IDs
LEGACY_L2_TYPE_MAP: dict[str, dict[str, Any]] = {
    "clip_applied": {"type_id": "structure_secured", "method": "clip"},
    "vessel_duct_cut": {"type_id": "structure_transected"},
    "stapler_fire": {"type_id": "stapler_fired"},
    "hemostasis_done": {"type_id": "incident_controlled"},
    "specimen_pack": {"type_id": "specimen_status_changed", "state": "packed"},
    "specimen_extract": {"type_id": "specimen_status_changed", "state": "extracted"},
    "drain_placed": {"type_id": "device_positioned", "target_zh": "腹腔引流管"},
    "intraop_adverse_event": {"type_id": "adverse_event_detected"},
    "bile_leak_perforation": {"type_id": "adverse_event_detected", "target_zh": "胆囊穿孔/胆汁漏"},
    "appendix_transected": {"type_id": "structure_transected", "target_zh": "阑尾根部"},
    "pringle_clamp_on": {"type_id": "occlusion_changed", "target_zh": "第一肝门(Pringle)", "result": "occlusion_on"},
    "pringle_clamp_off": {"type_id": "occlusion_changed", "target_zh": "第一肝门(Pringle)", "result": "occlusion_off"},
    "renal_artery_clamp_on": {"type_id": "occlusion_changed", "target_zh": "肾动脉", "result": "occlusion_on"},
    "renal_artery_clamp_off": {"type_id": "occlusion_changed", "target_zh": "肾动脉", "result": "occlusion_off"},
    "ttube_inserted": {"type_id": "device_positioned", "target_zh": "T型引流管"},
    "mesh_deployed": {"type_id": "device_positioned", "target_zh": "疝修补补片"},
    "mesh_fixation": {"type_id": "mesh_fixation_completed", "target_zh": "疝修补补片"},
    "anastomosis_leak_test": {"type_id": "verification_result", "method": "leak_test"},
}


# Structured L2 attribute options (lightweight closed-set enums to replace free-text ambiguity)
L2_ATTRIBUTE_ONTOLOGY: dict[str, list[dict[str, str]]] = {
    "methods": [
        {"code": "unspecified", "label_zh": "未指定 / 常规"},
        {"code": "clip", "label_zh": "施夹 (钛夹 / Hem-o-lok)"},
        {"code": "scissors", "label_zh": "腔镜剪刀冷离断"},
        {"code": "bipolar_ligasure", "label_zh": "双极电凝 / LigaSure"},
        {"code": "ultrasonic", "label_zh": "超声刀"},
        {"code": "monopolar_hook", "label_zh": "单极电钩 / 电铲"},
        {"code": "stapler", "label_zh": "切割吻合器 (直线/管型)"},
        {"code": "endoloop_ligation", "label_zh": "Endoloop 套扎 / 结扎"},
        {"code": "suture", "label_zh": "手工缝合 / 缝扎"},
        {"code": "vascular_clamp_tape", "label_zh": "阻断带 / Bulldog 血管夹"},
        {"code": "compression_gauze", "label_zh": "纱布压迫止血"},
        {"code": "leak_test", "label_zh": "气密 / 注水试漏"},
        {"code": "icg_perfusion", "label_zh": "ICG 荧光血供灌注"},
        {"code": "icg_biliary", "label_zh": "ICG 荧光胆道显影"},
        {"code": "ioc_ious_scope", "label_zh": "术中造影 / 超声 / 胆道镜复查"},
    ],
    "side_roles": [
        {"code": "na", "label_zh": "不适用"},
        {"code": "retained_proximal", "label_zh": "保留侧 / 近端"},
        {"code": "specimen_distal", "label_zh": "标本侧 / 远端"},
        {"code": "left", "label_zh": "左侧"},
        {"code": "right", "label_zh": "右侧"},
        {"code": "bilateral", "label_zh": "双侧"},
    ],
    "results": [
        {"code": "achieved_pass", "label_zh": "已完成 / 确认通过 (阴性)"},
        {"code": "occlusion_on", "label_zh": "阻断开始 (on)"},
        {"code": "occlusion_off", "label_zh": "阻断解除 (off)"},
        {"code": "packed", "label_zh": "已完全入袋 (packed)"},
        {"code": "extracted", "label_zh": "已取出体外 (extracted)"},
        {"code": "partial_temporary", "label_zh": "部分完成 / 暂时控制"},
        {"code": "abnormal_fail", "label_zh": "未通过 / 发现渗漏、残石或失效"},
        {"code": "indeterminate", "label_zh": "证据不足 / 不可判定"},
    ],
    "evidences": [
        {"code": "direct_visible", "label_zh": "画面直接清晰可见"},
        {"code": "indirect_evidence", "label_zh": "间接证据推断"},
        {"code": "not_observable", "label_zh": "遮挡或未拍到（不可观察）"},
    ],
    # MultiBypass140 (2025 IAE) / ClassIntra 0-5 intraoperative adverse event severity & 5-class taxonomy
    "iae_grades": [
        {"code": "unspecified", "label_zh": "未分级（选填）"},
        {"code": "grade_0", "label_zh": "0 级 · 轻微无影响（无需额外处理）"},
        {"code": "grade_1", "label_zh": "1 级 · 轻度（简单术中处理，无后果）"},
        {"code": "grade_2", "label_zh": "2 级 · 中度（明确止血/修补，轻度延长手术）"},
        {"code": "grade_3", "label_zh": "3 级 · 较重（显著额外措施/输血/改方案）"},
        {"code": "grade_4", "label_zh": "4 级 · 危重（危及生命/中转或器官受损）"},
        {"code": "grade_5", "label_zh": "5 级 · 致命（术中死亡）"},
    ],
    "iae_categories": [
        {"code": "unspecified", "label_zh": "未分类（选填）"},
        {"code": "bleeding", "label_zh": "出血性事件（血管/创面活动出血）"},
        {"code": "mechanical_organ_injury", "label_zh": "机械/脏器穿孔或撕裂损伤"},
        {"code": "thermal_injury", "label_zh": "能量热损伤（电钩/超声刀/双极）"},
        {"code": "device_stapler_failure", "label_zh": "器械/吻合器/施夹故障或夹子滑脱"},
        {"code": "spillage_contamination", "label_zh": "胆汁/结石/肠液/粪石溢出污染"},
    ],
}

# Video-level intraoperative clinical difficulty scales (cross-CholeAct Parkland + Appendix300 Gomes)
CLINICAL_DIFFICULTY_SCALES: dict[str, dict[str, Any]] = {
    "parkland": {
        "scale_id": "parkland",
        "label_zh": "Parkland 胆囊炎严重度分级（选填）",
        "procedures": ["hospital_lc", "lc_lcbde"],
        "options": [
            {"code": "", "label_zh": "不填 / 未评估"},
            {"code": "1", "label_zh": "1 级 · 正常胆囊，无粘连"},
            {"code": "2", "label_zh": "2 级 · 胆囊颈轻度粘连"},
            {"code": "3", "label_zh": "3 级 · 充血水肿 / 胆囊体粘连 / 积液"},
            {"code": "4", "label_zh": "4 级 · 大部粘连包裹 / 胆囊嵌顿或肝内胆囊"},
            {"code": "5", "label_zh": "5 级 · 坏疽穿孔 / 致密包裹完全不可见胆囊"},
        ],
    },
    "gomes": {
        "scale_id": "gomes",
        "label_zh": "Gomes 阑尾炎腹腔镜分级（选填）",
        "procedures": ["appendectomy"],
        "options": [
            {"code": "", "label_zh": "不填 / 未评估"},
            {"code": "0", "label_zh": "0 级 · 正常阑尾"},
            {"code": "1", "label_zh": "1 级 · 充血水肿（单纯性）"},
            {"code": "2", "label_zh": "2 级 · 纤维素渗出（化脓性）"},
            {"code": "3A", "label_zh": "3A 级 · 节段坏死（无穿孔）"},
            {"code": "3B", "label_zh": "3B 级 · 根部坏死"},
            {"code": "4A", "label_zh": "4A 级 · 穿孔伴局部脓肿"},
            {"code": "4B", "label_zh": "4B 级 · 局部腹膜炎"},
            {"code": "5", "label_zh": "5 级 · 弥漫性腹膜炎"},
        ],
    },
}


# Procedure-tailored Clinical Quick Presets (10 hotkeys 1-9, 0 per procedure!)
# Clinicians see intuitive specialty Chinese buttons; underlying records emit unified V2 L2 ontology!
def _preset(
    preset_id: str,
    label_zh: str,
    type_id: str,
    color: str,
    hint: str,
    target_zh: str = "",
    method: str = "unspecified",
    side_role: str = "na",
    result: str = "achieved_pass",
) -> dict[str, Any]:
    return {
        "preset_id": preset_id,
        "label_zh": label_zh,
        "type_id": type_id,
        "color": color,
        "hint": hint,
        "defaults": {
            "target_zh": target_zh,
            "method": method,
            "side_role": side_role,
            "result": result,
            "evidence": "direct_visible",
        },
    }


PACK_L2_QUICK_PRESETS: dict[str, list[dict[str, Any]]] = {
    "lc_lcbde": [
        _preset("lc_cvs", "CVS 安全视野达成", "safety_checkpoint", "#0d9488", "肝胆三角清理充分、仅两结构入胆囊的最早清晰证据时刻", "CVS关键安全视野"),
        _preset("lc_clip_art", "胆囊动脉施夹", "structure_secured", "#db2777", "胆囊动脉近/远端施夹闭合瞬间", "胆囊动脉", "clip", "retained_proximal"),
        _preset("lc_clip_duct", "胆囊管施夹", "structure_secured", "#be185d", "胆囊管近/远端施夹闭合瞬间", "胆囊管", "clip", "retained_proximal"),
        _preset("lc_cut_vd", "动脉/胆囊管离断", "structure_transected", "#e11d48", "剪刀或能量器械离断胆囊动脉或胆囊管瞬间", "胆囊动脉/胆囊管", "scissors"),
        _preset("lc_gb_detach", "胆囊完全离体", "specimen_detached", "#d97706", "胆囊从肝床最后连接完全剥离瞬间", "胆囊"),
        _preset("lc_cbd_inc", "胆总管切开", "cbd_incision", "#b4538a", "纵行切开胆总管前壁瞬间", "胆总管前壁"),
        _preset("lc_scope_stone", "胆道镜入管/取石", "stone_extracted", "#0284c7", "胆管结石取出瞬间（可在下方切换胆道镜入管或无残石验证）", "胆总管结石", "ioc_ious_scope"),
        _preset("lc_ttube", "T管置入就位", "device_positioned", "#0f766e", "T型引流管短臂置入胆总管就位瞬间", "T型引流管"),
        _preset("lc_cbd_close", "胆总管缝合完成", "closure_completed", "#16a34a", "胆总管前壁切口缝合闭合完成（可另记注水检漏验证）", "胆总管切口", "suture"),
        _preset("lc_bleed_ctrl", "出血/异常或止血", "bleeding_onset", "#dc2626", "新发活动性出血起始时刻（止血完成后可切至「止血/异常控制完成」并关联同组）", "术野出血点"),
    ],
    "hospital_lc": [
        _preset("hlc_cvs", "CVS 安全视野达成", "safety_checkpoint", "#0d9488", "首次满足 CVS 判据的最早清晰证据时刻（建议早于首次施夹）", "CVS关键安全视野"),
        _preset("hlc_clip_art", "胆囊动脉施夹", "structure_secured", "#db2777", "胆囊动脉施夹闭合释放瞬间", "胆囊动脉", "clip", "retained_proximal"),
        _preset("hlc_clip_duct", "胆囊管施夹", "structure_secured", "#be185d", "胆囊管施夹闭合释放瞬间（可在右侧区分近端/远端）", "胆囊管", "clip", "retained_proximal"),
        _preset("hlc_cut_vd", "动脉/胆囊管离断", "structure_transected", "#e11d48", "剪刀剪断胆囊动脉或胆囊管瞬间", "胆囊管/胆囊动脉", "scissors"),
        _preset("hlc_gb_detach", "胆囊完全离体", "specimen_detached", "#d97706", "胆囊与肝床最后连接分离、切除完成瞬间", "胆囊"),
        _preset("hlc_pack", "胆囊完全入袋", "specimen_status_changed", "#7c3aed", "胆囊最后可见部分完全越过袋口进入取物袋瞬间", "胆囊", "unspecified", "na", "packed"),
        _preset("hlc_extract", "标本取出体外", "specimen_status_changed", "#6d28d9", "取物袋经戳孔完整取出体外瞬间（未拍到请在证据选不可观察）", "胆囊", "unspecified", "na", "extracted"),
        _preset("hlc_bleed", "活动性出血开始", "bleeding_onset", "#dc2626", "可见新发持续性活动出血起始时刻", "胆囊床/三角血管"),
        _preset("hlc_hemo", "止血/异常控制完成", "incident_controlled", "#ea580c", "去除遮挡确认出血停止或渗漏控制完成瞬间", "胆囊床/三角血管"),
        _preset("hlc_bile_adv", "穿孔/胆汁漏发现", "adverse_event_detected", "#ca8a04", "首次发现胆囊破损、胆汁/结石溢出或夹子滑脱瞬间", "胆囊穿孔/胆汁漏"),
    ],
    "appendectomy": [
        _preset("ap_exposed", "阑尾完全显露", "safety_checkpoint", "#0d9488", "阑尾全程及根部与盲肠交界清晰完全显露时刻（对标 Appendix300 关键里程碑）", "阑尾"),
        _preset("ap_meso", "阑尾系膜血供控制", "structure_secured", "#db2777", "阑尾动脉/系膜完成施夹、超声刀或双极闭合瞬间", "阑尾系膜/动脉", "bipolar_ligasure"),
        _preset("ap_base_sec", "阑尾根部控制完成", "structure_secured", "#be185d", "阑尾根部完成 Endoloop 套扎、Hem-o-lok 施夹或缝扎瞬间", "阑尾根部", "endoloop_ligation", "retained_proximal"),
        _preset("ap_base_cut", "阑尾根部离断", "structure_transected", "#e11d48", "阑尾根部剪断或吻合器击发离断瞬间（若已离体可同步勾选标本离体）", "阑尾根部", "scissors"),
        _preset("ap_detach", "阑尾完全离体", "specimen_detached", "#d97706", "阑尾根部与系膜全部离断、完全游离瞬间", "阑尾"),
        _preset("ap_pack", "标本完全入袋", "specimen_status_changed", "#7c3aed", "离体阑尾完全进入取物袋瞬间", "阑尾", "unspecified", "na", "packed"),
        _preset("ap_extract", "标本取出体外", "specimen_status_changed", "#6d28d9", "标本经戳孔完整取出体外瞬间", "阑尾", "unspecified", "na", "extracted"),
        _preset("ap_verify", "残端无渗漏复查", "verification_result", "#2563eb", "复查阑尾残端、系膜及盆腔无渗血无漏确认瞬间", "阑尾残端", "unspecified"),
        _preset("ap_bleed", "活动性出血开始", "bleeding_onset", "#dc2626", "新发活动性出血起始时刻", "阑尾系膜/盲肠"),
        _preset("ap_adv", "穿孔/内容物溢出", "adverse_event_detected", "#ca8a04", "术中操作致阑尾破裂、粪石或肠内容物溢出（既有原发穿孔请注明）", "阑尾/粪石溢出"),
    ],
    "hernia_repair": [
        _preset("hr_safe", "耻骨肌孔安全显露", "safety_checkpoint", "#0d9488", "死亡冠/疼痛三角/危险三角与精索腹壁化关键边界明确显露时刻", "耻骨肌孔安全视野"),
        _preset("hr_reduce", "疝内容物还纳完成", "hernia_reduced", "#0f766e", "疝内容物/疝囊完全还纳或离断处理完成瞬间", "疝囊/疝内容物"),
        _preset("hr_mesh_pos", "补片展平最终就位", "device_positioned", "#0284c7", "补片完全覆盖耻骨肌孔、边缘平整无卷曲的最终就位时刻", "疝修补补片"),
        _preset("hr_mesh_fix", "补片固定完成", "mesh_fixation_completed", "#2563eb", "补片钉合/缝合/涂胶全部固定完成瞬间（可在 count 记钉数）", "疝修补补片"),
        _preset("hr_peri_close", "TAPP 腹膜关闭完成", "closure_completed", "#16a34a", "TAPP 腹膜瓣连续缝合或钉合完全闭合瞬间", "腹膜瓣", "suture"),
        _preset("hr_bleed", "出血开始", "bleeding_onset", "#dc2626", "腹壁下血管/死亡冠等新发活动出血起始时刻", "腹壁下/死亡冠血管"),
        _preset("hr_hemo", "止血/破口修复完成", "incident_controlled", "#ea580c", "出血停止或 TEP 意外腹膜破口修补完成瞬间", "出血点/腹膜破口"),
        _preset("hr_adv", "腹膜破口/脏器损伤", "adverse_event_detected", "#ca8a04", "TEP 意外腹膜破口、膀胱/输精管/神经损伤发现瞬间", "腹膜破口/邻近结构"),
        _preset("hr_verify", "放气展片终末确认", "verification_result", "#7c3aed", "直视放气确认补片无卷曲移位瞬间", "疝修补补片"),
        _preset("hr_drain", "引流管就位(选)", "device_positioned", "#0f766e", "必要时放置腹膜前引流管就位瞬间", "腹膜前引流管"),
    ],
    "hepatectomy": [
        _preset("lv_pringle_on", "肝门阻断开始(Pringle)", "occlusion_changed", "#0284c7", "收紧第一肝门阻断带开始入肝血流阻断瞬间", "第一肝门(Pringle)", "vascular_clamp_tape", "na", "occlusion_on"),
        _preset("lv_pringle_off", "肝门阻断解除", "occlusion_changed", "#0ea5e9", "松开第一肝门阻断带解除阻断瞬间（建议关联同组 episode_id）", "第一肝门(Pringle)", "vascular_clamp_tape", "na", "occlusion_off"),
        _preset("lv_pedicle_sec", "Glisson蒂/肝静脉控制", "structure_secured", "#db2777", "肝蒂或肝静脉主干完成施夹、结扎或闭合瞬间", "Glisson蒂/肝静脉", "clip"),
        _preset("lv_pedicle_cut", "肝蒂/肝静脉离断", "structure_transected", "#e11d48", "肝蒂、肝静脉主干或肝内大管道离断瞬间", "肝蒂/肝静脉", "stapler"),
        _preset("lv_stapler", "吻合器击发", "stapler_fired", "#c026d3", "直线切割吻合器击发离断肝蒂或肝静脉瞬间", "肝蒂/肝静脉", "stapler"),
        _preset("lv_detach", "肝标本完全离体", "specimen_detached", "#d97706", "肝实质最后组织桥离断、切除标本完全游离瞬间", "肝切除标本"),
        _preset("lv_verify", "断面止血/胆漏复查", "verification_result", "#2563eb", "白纱布蘸拭或冲洗复查肝断面无渗血无胆漏结果确认时刻", "肝断面"),
        _preset("lv_bleed", "肝断面/静脉出血", "bleeding_onset", "#dc2626", "肝静脉分支或断面新发活动出血起始时刻", "肝断面/肝静脉"),
        _preset("lv_hemo", "止血/缝扎控制完成", "incident_controlled", "#ea580c", "电凝、钛夹或缝扎后确认出血停止瞬间", "肝断面/肝静脉"),
        _preset("lv_drain", "腹腔引流管就位", "device_positioned", "#0f766e", "肝断面旁腹腔引流管放置就位瞬间", "腹腔引流管"),
    ],
    "splenectomy": [
        _preset("sp_art_ctrl", "脾动脉近端控制", "structure_secured", "#db2777", "胰腺上缘脾动脉主干施夹/结扎预控制瞬间", "脾动脉主干", "clip", "retained_proximal"),
        _preset("sp_short_g", "胃短血管控制/离断", "structure_transected", "#e11d48", "胃脾韧带胃短血管凝闭离断瞬间", "胃短血管", "ultrasonic"),
        _preset("sp_hilum_staple", "脾蒂吻合器击发", "stapler_fired", "#c026d3", "直线切割吻合器闭合击发离断脾蒂瞬间", "脾蒂血管", "stapler"),
        _preset("sp_hilum_cut", "脾蒂血管最终离断", "structure_transected", "#be185d", "脾动静脉主干完全离断瞬间", "脾动静脉"),
        _preset("sp_detach", "脾脏完全离体", "specimen_detached", "#d97706", "脾膈/脾肾韧带全部游离、脾脏完全离体瞬间", "脾脏"),
        _preset("sp_pack", "脾脏完全入袋", "specimen_status_changed", "#7c3aed", "离体脾脏完全进入取物袋（含袋内粉碎前）瞬间", "脾脏", "unspecified", "na", "packed"),
        _preset("sp_verify", "胰尾/脾窝复查确认", "verification_result", "#2563eb", "复查脾窝无渗血、胰尾完整无损伤确认时刻", "脾窝/胰尾"),
        _preset("sp_bleed", "脾包膜/脾蒂出血", "bleeding_onset", "#dc2626", "脾包膜撕裂或脾蒂出血起始时刻", "脾包膜/脾蒂"),
        _preset("sp_hemo", "止血控制完成", "incident_controlled", "#ea580c", "确认脾窝或血管出血完全控制瞬间", "脾窝/脾蒂"),
        _preset("sp_drain", "脾窝引流管就位", "device_positioned", "#0f766e", "脾窝引流管放置就位瞬间", "脾窝引流管"),
    ],
    "gastrectomy_v04": [
        _preset("gs_vasc_sec", "胃周血管根部控制", "structure_secured", "#db2777", "胃网膜右/胃右/胃左动静脉根部施夹或结扎完成瞬间", "胃左/胃网膜右血管", "clip", "retained_proximal"),
        _preset("gs_vasc_cut", "关键血管离断", "structure_transected", "#e11d48", "胃周主要供应血管离断瞬间", "胃周主干血管"),
        _preset("gs_gi_cut", "十二指肠/胃/食管离断", "structure_transected", "#be185d", "直线吻合器或器械完成消化道离断瞬间", "十二指肠/胃/食管", "stapler"),
        _preset("gs_stapler", "吻合器击发", "stapler_fired", "#c026d3", "消化道离断或吻合单次吻合器击发完成瞬间", "消化道吻合口", "stapler"),
        _preset("gs_detach", "胃标本完全离体", "specimen_detached", "#d97706", "肿瘤及切除胃标本最后连接完全分离瞬间", "胃切除标本"),
        _preset("gs_anast", "吻合构建完成", "anastomosis_completed", "#15803d", "Billroth / Roux-en-Y 指定吻合口全部构建完成瞬间", "消化道吻合口"),
        _preset("gs_close", "共同开口/残端关闭", "closure_completed", "#16a34a", "吻合共同开口或十二指肠残端加固缝合完成瞬间", "共同开口/残端", "suture"),
        _preset("gs_leak", "吻合口试漏结果", "verification_result", "#2563eb", "充气或美蓝注水试漏检查获得明确结果（机械完整性）", "消化道吻合口", "leak_test"),
        _preset("gs_icg", "ICG 血供灌注评估", "verification_result", "#0d9488", "ICG 荧光观察吻合口/残胃血供灌注获得明确结果", "消化道吻合口", "icg_perfusion"),
        _preset("gs_bleed", "出血开始/止血控制", "bleeding_onset", "#dc2626", "胰缘或血管蒂新发活动出血起始时刻（止血完成可切至控制完成配对）", "胰上缘/血管蒂"),
    ],
    "colorectal_v04": [
        _preset("cr_safe", "输尿管/神经安全辨认", "safety_checkpoint", "#0d9488", "左/右侧输尿管或盆丛自主神经保护性明确辨认时刻", "输尿管/自主神经"),
        _preset("cr_vasc_sec", "IMA/IMV/回结肠控制", "structure_secured", "#db2777", "中央血管根部（IMA/IMV/ICA 等）施夹或结扎完成瞬间", "IMA/IMV根部", "clip", "retained_proximal"),
        _preset("cr_vasc_cut", "中央血管离断", "structure_transected", "#e11d48", "中央供应血管离断瞬间", "中央血管根部"),
        _preset("cr_bowel_cut", "近/远端肠管离断", "structure_transected", "#be185d", "直线吻合器或器械完成肠管离断瞬间", "近/远端结直肠", "stapler"),
        _preset("cr_detach", "肠管标本完全离体", "specimen_detached", "#d97706", "肿瘤肠段及系膜完全游离离体瞬间", "结直肠标本"),
        _preset("cr_anast", "肠肠/直肠吻合完成", "anastomosis_completed", "#15803d", "管型或侧侧消化道吻合构建全部完成瞬间", "结直肠吻合口", "stapler"),
        _preset("cr_close", "共同开口/造口完成", "closure_completed", "#16a34a", "共同开口关闭或造口构建完成瞬间", "共同开口/造口", "suture"),
        _preset("cr_leak", "充气试漏结果", "verification_result", "#2563eb", "直肠充气/注水试漏及切割环完整性检查结果确认时刻", "直肠吻合口", "leak_test"),
        _preset("cr_icg", "ICG 肠管灌注评估", "verification_result", "#0d9488", "ICG 荧光评估肠管血供灌注结果确认时刻", "吻合口肠管", "icg_perfusion"),
        _preset("cr_bleed", "骶前/系膜出血", "bleeding_onset", "#dc2626", "骶前静脉丛或系膜新发活动出血起始时刻", "骶前/肠系膜"),
    ],
    "nephrectomy": [
        _preset("rn_safe", "肾蒂血管辨认确认", "safety_checkpoint", "#0d9488", "阻断或离断前清晰辨认肾动脉/肾静脉解剖关系时刻", "肾动脉/肾静脉"),
        _preset("rn_clamp_on", "肾动脉阻断(开始)", "occlusion_changed", "#0284c7", "Bulldog 夹闭合阻断肾动脉瞬间（记录机械阻断起点）", "肾动脉", "vascular_clamp_tape", "na", "occlusion_on"),
        _preset("rn_clamp_off", "肾动脉开放(解除)", "occlusion_changed", "#0ea5e9", "取下肾动脉阻断夹解除机械阻断瞬间（建议关联同组 episode_id）", "肾动脉", "vascular_clamp_tape", "na", "occlusion_off"),
        _preset("rn_hilum_cut", "肾蒂/输尿管离断", "structure_transected", "#e11d48", "全肾切除中肾动脉、肾静脉或输尿管离断瞬间", "肾动静脉/输尿管"),
        _preset("rn_detach", "肿瘤/肾脏完全离体", "specimen_detached", "#d97706", "肾部分切除肿瘤完整剜除或全肾完全离体瞬间", "肾肿瘤/全肾"),
        _preset("rn_suture", "肾实质/集合系统缝合", "closure_completed", "#16a34a", "集合系统修补或肾实质创面重建缝合完成瞬间", "肾创面/集合系统", "suture"),
        _preset("rn_verify", "开放后创面无渗血确认", "verification_result", "#2563eb", "松开阻断后观察肾创面无活动性出血及尿漏确认时刻", "肾创面"),
        _preset("rn_pack", "标本完全入袋", "specimen_status_changed", "#7c3aed", "肿瘤或全肾标本完全进入取物袋瞬间", "肾肿瘤/全肾", "unspecified", "na", "packed"),
        _preset("rn_bleed", "肾创面/肾蒂出血", "bleeding_onset", "#dc2626", "创面或肾蒂血管新发活动出血起始时刻", "肾创面/肾蒂"),
        _preset("rn_drain", "肾周引流管就位", "device_positioned", "#0f766e", "肾周/后腹膜引流管放置就位瞬间", "肾周引流管"),
    ],
    "hysterectomy": [
        _preset("gy_ureter", "输尿管保护性辨认", "safety_checkpoint", "#0d9488", "处理子宫动脉或宫旁前清晰辨认输尿管走行时刻（可标左/右侧）", "输尿管", "unspecified", "left"),
        _preset("gy_ut_sec", "子宫动静脉控制", "structure_secured", "#db2777", "左/右侧子宫动静脉凝闭、施夹或结扎完成瞬间", "子宫动静脉", "bipolar_ligasure", "left"),
        _preset("gy_ut_cut", "子宫动脉/韧带离断", "structure_transected", "#e11d48", "子宫动静脉或骨盆漏斗韧带离断瞬间", "子宫动静脉/韧带"),
        _preset("gy_colpo", "阴道穹窿环切完成", "colpotomy_complete", "#9333ea", "环形切开阴道穹窿完成时刻（若同时离体可勾选标本离体）", "阴道穹窿"),
        _preset("gy_detach", "子宫完全离体", "specimen_detached", "#d97706", "子宫最后连接完全离断瞬间", "子宫"),
        _preset("gy_cuff", "阴道残端缝合完成", "closure_completed", "#16a34a", "阴道残端连续/间断缝合完全闭合瞬间", "阴道残端", "suture"),
        _preset("gy_extract", "子宫标本取出", "specimen_status_changed", "#6d28d9", "子宫经阴道或装袋取出体外瞬间", "子宫", "unspecified", "na", "extracted"),
        _preset("gy_verify", "输尿管蠕动/膀胱检查", "verification_result", "#2563eb", "复查双侧输尿管蠕动正常或膀胱注水完整性确认时刻", "输尿管/膀胱"),
        _preset("gy_bleed", "宫旁/残端出血", "bleeding_onset", "#dc2626", "宫旁静脉丛或阴道残端新发活动出血起始时刻", "宫旁/阴道残端"),
        _preset("gy_adv", "膀胱/输尿管/肠管损伤", "adverse_event_detected", "#ca8a04", "膀胱、输尿管或直肠意外损伤发现瞬间", "膀胱/输尿管/直肠"),
    ],
    "generic_laparoscopy": [
        _preset("gn_safe", "关键安全前提确认", "safety_checkpoint", "#0d9488", "重要解剖边界或保护结构首次明确确认时刻", "关键安全视野"),
        _preset("gn_sec", "关键结构控制完成", "structure_secured", "#db2777", "主要血管或管道完成施夹、套扎、缝扎或能量闭合瞬间", "主要血管/管道", "clip"),
        _preset("gn_cut", "关键结构离断", "structure_transected", "#e11d48", "主要血管、管道或组织蒂离断瞬间", "主要血管/管道"),
        _preset("gn_stapler", "吻合器击发", "stapler_fired", "#c026d3", "切割吻合器有效击发完成瞬间", "目标组织", "stapler"),
        _preset("gn_detach", "标本完全离体", "specimen_detached", "#d97706", "靶器官或病灶最后连接完全分离瞬间", "切除标本"),
        _preset("gn_close", "关闭/吻合完成", "closure_completed", "#16a34a", "缺损/残端关闭或消化道吻合构建完成瞬间", "切口/吻合口", "suture"),
        _preset("gn_verify", "安全检查/试漏结果", "verification_result", "#2563eb", "试漏、ICG灌注、造影或创面复查获得明确结果时刻", "吻合口/创面"),
        _preset("gn_bleed", "活动性出血开始", "bleeding_onset", "#dc2626", "新发持续性活动出血起始时刻", "术野出血点"),
        _preset("gn_ctrl", "止血/异常修复完成", "incident_controlled", "#ea580c", "确认出血停止或意外损伤修复完成瞬间", "术野出血/损伤点"),
        _preset("gn_pack_dev", "标本入袋/材料就位", "specimen_status_changed", "#7c3aed", "标本完全入袋（或切至重要材料就位标记引流管/补片）", "切除标本", "unspecified", "na", "packed"),
    ],
}


# Controlled closed-set L3 Ontology (Cross-specialty Laparoscopic Core + Specialty Target Groups + Controlled Fallback)
COMMON_L3_ONTOLOGY: dict[str, Any] = {
    "tracks": [
        {"id": "right_hand", "label_zh": "主操作 (右手)", "color": "#38bdf8"},
        {"id": "left_hand", "label_zh": "辅助操作 (左手)", "color": "#a78bfa"},
        {"id": "assistant", "label_zh": "助手器械", "color": "#34d399"},
        {"id": "uncertain", "label_zh": "遮挡 / 不确定区间", "color": "#94a3b8"},
    ],
    "positions": [
        {"code": "right", "label_zh": "右侧入路 (right)"},
        {"code": "left", "label_zh": "左侧入路 (left)"},
        {"code": "upper", "label_zh": "上方入路 (upper)"},
        {"code": "lower", "label_zh": "下方入路 (lower)"},
        {"code": "center", "label_zh": "中央/主视野 (center)"},
    ],
    "instruments": [
        {"code": "grasper", "label_zh": "无损伤抓钳 / 肠钳 (grasper)"},
        {"code": "dissector", "label_zh": "分离钳 (dissector)"},
        {"code": "electrocautery_hook", "label_zh": "单极电钩 / 电铲 (electrocautery_hook)"},
        {"code": "bipolar_forceps", "label_zh": "双极电凝钳 (bipolar_forceps)"},
        {"code": "ultrasonic_shears", "label_zh": "超声刀 / CUSA (ultrasonic_shears)"},
        {"code": "ligasure", "label_zh": "血管闭合器 LigaSure (ligasure)"},
        {"code": "scissors", "label_zh": "腔镜剪刀 (scissors)"},
        {"code": "clip_applier", "label_zh": "施夹器 (clip_applier)"},
        {"code": "stapler", "label_zh": "切割吻合器 (stapler)"},
        {"code": "tacker_stapler", "label_zh": "补片钉枪 / 医用胶推送器 (tacker_stapler)"},
        {"code": "needle_holder", "label_zh": "持针器 (needle_holder)"},
        {"code": "suction_irrigation", "label_zh": "冲洗吸引管 (suction_irrigation)"},
        {"code": "choledochoscope", "label_zh": "胆道镜 (choledochoscope)"},
        {"code": "stone_basket", "label_zh": "取石网篮 / 导丝 (stone_basket)"},
        {"code": "vascular_clamp", "label_zh": "血管阻断夹 / 阻断带 (vascular_clamp)"},
        {"code": "retrieval_device", "label_zh": "取物袋推送器 (retrieval_device)"},
        {"code": "trocar", "label_zh": "穿刺套管 (trocar)"},
        {"code": "unknown_forceps", "label_zh": "未知钳类 (unknown_forceps)"},
    ],
    "verbs": [
        {"code": "grasp", "label_zh": "夹持 (grasp)", "rule": "稳定夹持/调整，无明显持续暴露张力"},
        {"code": "retract", "label_zh": "牵拉暴露 (retract)", "rule": "施加组织张力/位移以持续暴露术野"},
        {"code": "blunt_dissect", "label_zh": "钝性分离 (blunt_dissect)", "rule": "推拨/撑开使组织界面实际打开"},
        {"code": "energy_dissect", "label_zh": "能量分离 (energy_dissect)", "rule": "通电/超声产生热响应且界面实际分开"},
        {"code": "coagulate", "label_zh": "电凝止血 (coagulate)", "rule": "对出血点/组织施以局部热凝固而无平面切开"},
        {"code": "clip", "label_zh": "施夹 (clip)", "rule": "新夹送达目标并释放闭合（不含空移或静态已有夹）"},
        {"code": "unclip", "label_zh": "松夹/调夹/取夹 (unclip)", "rule": "松开、调整或取出已施放的止血夹/生物夹（对应 cross-CholeAct Unclipping）"},
        {"code": "cut", "label_zh": "剪断/切开 (cut)", "rule": "工作端切割致组织连续性中断"},
        {"code": "clamp_unclamp", "label_zh": "阻断/开放血流 (clamp_unclamp)", "rule": "施放或松开肝门阻断带/肾动脉 Bulldog 夹等"},
        {"code": "needle_drive", "label_zh": "进针穿壁 (needle_drive)", "rule": "须见缝针实际穿入组织（悬空调针仅记 grasp + suture_needle）"},
        {"code": "pull_suture", "label_zh": "拉线收紧 (pull_suture)", "rule": "牵拉缝线使切口对合或保持张力"},
        {"code": "tie_knot", "label_zh": "打结 (tie_knot)", "rule": "线结形成并收紧"},
        {"code": "aspirate", "label_zh": "吸引 (aspirate)", "rule": "液体/烟雾向管端流动并减少"},
        {"code": "irrigate", "label_zh": "冲洗 (irrigate)", "rule": "冲洗液从管端喷出冲刷术野"},
        {"code": "compress", "label_zh": "压迫 (compress)", "rule": "压住纱布或出血点止血"},
        {"code": "wipe", "label_zh": "擦拭 (wipe)", "rule": "持纱布沿组织表面擦拭（direct=组织, mediator=gauze）"},
        {"code": "place_material", "label_zh": "置入导管/补片/耗材 (place_material)", "rule": "置入 T 管、引流管、补片、纱布、防粘连膜等"},
        {"code": "explore_extract_stone", "label_zh": "镜检/取石 (explore_extract_stone)", "rule": "胆道镜入管腔探查或网篮套取结石"},
        {"code": "staple", "label_zh": "击发吻合/钉合 (staple)", "rule": "吻合器或补片钉枪闭合击发完成离断、吻合或固定"},
        {"code": "pack", "label_zh": "装袋 (pack)", "rule": "离体标本主动越过袋口进入取物袋"},
        {"code": "retrieve", "label_zh": "取出体外 (retrieve)", "rule": "标本袋/纱布/结石经戳孔拖出体外"},
        {"code": "idle_no_action", "label_zh": "静止悬停/无操作 (idle_no_action)", "rule": "器械可见但无主动组织作用（对齐 CholecT50 null_verb / cross-CholeAct Idle）"},
    ],
    "targets": [
        # 1. Universal Anatomy (present in ALL laparoscopic procedures)
        {"code": "target_organ", "label_zh": "靶器官/通用脏器 (target_organ)", "group": "通用解剖"},
        {"code": "tumor_lesion", "label_zh": "肿瘤/病灶 (tumor_lesion)", "group": "通用解剖"},
        {"code": "artery", "label_zh": "动脉分支 (artery)", "group": "通用解剖"},
        {"code": "vein", "label_zh": "静脉分支 (vein)", "group": "通用解剖"},
        {"code": "vascular_pedicle", "label_zh": "血管蒂 (vascular_pedicle)", "group": "通用解剖"},
        {"code": "adhesion", "label_zh": "粘连组织 (adhesion)", "group": "通用解剖"},
        {"code": "peritoneum", "label_zh": "腹膜 (peritoneum)", "group": "通用解剖"},
        {"code": "omentum", "label_zh": "大网膜 (omentum)", "group": "通用解剖"},
        {"code": "mesentery", "label_zh": "系膜组织 (mesentery)", "group": "通用解剖"},
        {"code": "fascia_plane", "label_zh": "筋膜平面 (fascia_plane)", "group": "通用解剖"},
        {"code": "lymph_node", "label_zh": "淋巴结组织 (lymph_node)", "group": "通用解剖"},
        {"code": "abdominal_wall", "label_zh": "腹壁/戳孔 (abdominal_wall)", "group": "通用解剖"},
        {"code": "anastomosis", "label_zh": "吻合口/缝合口 (anastomosis)", "group": "通用解剖"},
        {"code": "specimen", "label_zh": "离体标本 (specimen)", "group": "通用解剖"},
        # 2. Universal Consumables & Media (NM409)
        {"code": "suture_needle", "label_zh": "缝针 (suture_needle)", "group": "通用耗材/介质"},
        {"code": "suture_thread", "label_zh": "缝线 (suture_thread)", "group": "通用耗材/介质"},
        {"code": "gauze", "label_zh": "纱布/止血纱布 (gauze)", "group": "通用耗材/介质"},
        {"code": "clip", "label_zh": "止血夹/钛夹 (clip)", "group": "通用耗材/介质"},
        {"code": "staple_line", "label_zh": "吻合钉线 (staple_line)", "group": "通用耗材/介质"},
        {"code": "mesh", "label_zh": "补片 (mesh)", "group": "通用耗材/介质"},
        {"code": "drain_tube", "label_zh": "引流管 (drain_tube)", "group": "通用耗材/介质"},
        {"code": "retrieval_bag", "label_zh": "取物袋 (retrieval_bag)", "group": "通用耗材/介质"},
        {"code": "blood_fluid", "label_zh": "血液/积液/脓液 (blood_fluid)", "group": "通用耗材/介质"},
        {"code": "smoke", "label_zh": "术野烟雾 (smoke)", "group": "通用耗材/介质"},
        # 3. Biliary (胆道)
        {"code": "gallbladder", "label_zh": "胆囊 (gallbladder)", "group": "胆道"},
        {"code": "cystic_duct", "label_zh": "胆囊管 (cystic_duct)", "group": "胆道"},
        {"code": "cystic_artery", "label_zh": "胆囊动脉 (cystic_artery)", "group": "胆道"},
        {"code": "cystic_pedicle", "label_zh": "胆囊蒂/Calot复合蒂 (cystic_pedicle)", "group": "胆道"},
        {"code": "cystic_plate", "label_zh": "胆囊板 (cystic_plate)", "group": "胆道"},
        {"code": "common_bile_duct", "label_zh": "胆总管 (common_bile_duct)", "group": "胆道"},
        {"code": "cbd_incision", "label_zh": "胆总管切口 (cbd_incision)", "group": "胆道"},
        {"code": "hepatoduodenal_ligament", "label_zh": "肝十二指肠韧带 (hepatoduodenal_ligament)", "group": "胆道"},
        {"code": "liver_bed", "label_zh": "肝床/胆囊床 (liver_bed)", "group": "胆道"},
        {"code": "gallstone", "label_zh": "胆管/胆囊结石 (gallstone)", "group": "胆道"},
        {"code": "t_tube", "label_zh": "T型引流管 (t_tube)", "group": "胆道"},
        # 4. HPB Liver / Spleen / Pancreas (肝胆胰)
        {"code": "liver_parenchyma", "label_zh": "肝实质/肝断面 (liver_parenchyma)", "group": "肝胆胰"},
        {"code": "glisson_pedicle", "label_zh": "Glisson 肝蒂 (glisson_pedicle)", "group": "肝胆胰"},
        {"code": "bile_duct", "label_zh": "肝内/肝门部胆管 (bile_duct)", "group": "肝胆胰"},
        {"code": "hepatic_vein", "label_zh": "肝静脉 (hepatic_vein)", "group": "肝胆胰"},
        {"code": "portal_vein", "label_zh": "门静脉 (portal_vein)", "group": "肝胆胰"},
        {"code": "spleen", "label_zh": "脾脏 (spleen)", "group": "肝胆胰"},
        {"code": "splenic_hilum", "label_zh": "脾门/脾蒂 (splenic_hilum)", "group": "肝胆胰"},
        {"code": "pancreas", "label_zh": "胰腺/胰尾 (pancreas)", "group": "肝胆胰"},
        # 5. GI / Appendectomy (胃肠)
        {"code": "stomach", "label_zh": "胃壁 (stomach)", "group": "胃肠"},
        {"code": "esophagus", "label_zh": "食管 (esophagus)", "group": "胃肠"},
        {"code": "duodenum", "label_zh": "十二指肠 (duodenum)", "group": "胃肠"},
        {"code": "jejunum_ileum", "label_zh": "小肠/空肠/回肠 (jejunum_ileum)", "group": "胃肠"},
        {"code": "appendix", "label_zh": "阑尾 (appendix)", "group": "胃肠"},
        {"code": "mesoappendix", "label_zh": "阑尾系膜/动脉 (mesoappendix)", "group": "胃肠"},
        {"code": "colon", "label_zh": "结肠/盲肠 (colon)", "group": "胃肠"},
        {"code": "rectum", "label_zh": "直肠 (rectum)", "group": "胃肠"},
        {"code": "mesocolon_mesorectum", "label_zh": "结直肠系膜 (mesocolon_mesorectum)", "group": "胃肠"},
        {"code": "nerve_plexus", "label_zh": "自主神经丛 (nerve_plexus)", "group": "胃肠"},
        {"code": "major_gi_vessel", "label_zh": "胃肠主干血管(IMA/胃左等) (major_gi_vessel)", "group": "胃肠"},
        # 6. Hernia & Abdominal Wall (疝与腹壁)
        {"code": "hernia_sac", "label_zh": "疝囊 (hernia_sac)", "group": "疝与腹壁"},
        {"code": "cooper_ligament", "label_zh": "Cooper 韧带 (cooper_ligament)", "group": "疝与腹壁"},
        {"code": "spermatic_cord", "label_zh": "精索/输精管 (spermatic_cord)", "group": "疝与腹壁"},
        {"code": "inferior_epigastric_vessels", "label_zh": "腹壁下血管 (inferior_epigastric_vessels)", "group": "疝与腹壁"},
        # 7. Urology & Gynecology (泌尿妇科)
        {"code": "kidney", "label_zh": "肾脏 (kidney)", "group": "泌尿妇科"},
        {"code": "renal_vessels", "label_zh": "肾动静脉 (renal_vessels)", "group": "泌尿妇科"},
        {"code": "adrenal_gland", "label_zh": "肾上腺 (adrenal_gland)", "group": "泌尿妇科"},
        {"code": "ureter", "label_zh": "输尿管 (ureter)", "group": "泌尿妇科"},
        {"code": "bladder", "label_zh": "膀胱 (bladder)", "group": "泌尿妇科"},
        {"code": "uterus", "label_zh": "子宫/宫颈 (uterus)", "group": "泌尿妇科"},
        {"code": "uterine_artery", "label_zh": "子宫动静脉 (uterine_artery)", "group": "泌尿妇科"},
        {"code": "round_ligament", "label_zh": "圆韧带 (round_ligament)", "group": "泌尿妇科"},
        {"code": "ovary_tube", "label_zh": "卵巢/输卵管 (ovary_tube)", "group": "泌尿妇科"},
        {"code": "vaginal_cuff", "label_zh": "阴道穹窿/残端 (vaginal_cuff)", "group": "泌尿妇科"},
        # 8. Controlled Fallback
        {"code": "other_anatomy", "label_zh": "其他结构（须写明） (other_anatomy)", "group": "扩展兜底"},
        {"code": "null_target", "label_zh": "无作用目标 (null_target)", "group": "扩展兜底"},
    ],
    "mediators": [
        {"code": "none", "label_zh": "无中介（直接接触目标）"},
        {"code": "gauze", "label_zh": "纱布 / 止血纱布 (gauze)"},
        {"code": "suture_needle", "label_zh": "缝针 (suture_needle)"},
        {"code": "suture_thread", "label_zh": "缝线 (suture_thread)"},
        {"code": "t_tube", "label_zh": "T型引流管 (t_tube)"},
        {"code": "drain_tube", "label_zh": "引流管 (drain_tube)"},
        {"code": "mesh", "label_zh": "补片 (mesh)"},
        {"code": "retrieval_bag", "label_zh": "取物袋 (retrieval_bag)"},
        {"code": "anti_adhesion_film", "label_zh": "防粘连膜/凝胶 (anti_adhesion_film)"},
        {"code": "other_material", "label_zh": "其他耗材/导管 (other_material)"},
    ],
    "certainties": [
        {"code": "visible_clear", "label_zh": "清晰可见 (visible_clear)"},
        {"code": "partially_occluded", "label_zh": "部分遮挡/需结合上下文 (partially_occluded)"},
        {"code": "uncertain", "label_zh": "模糊/烟雾/不确定 (uncertain)"},
    ],
    "retraction_qualities": [
        {"code": "not_applicable", "label_zh": "非牵拉动作（主操作有效动作）"},
        {"code": "effective_exposure", "label_zh": "辅助手：有效牵拉显露术野"},
        {"code": "static_hold", "label_zh": "辅助手：静态维持张力（常规夹持）"},
        {"code": "insufficient_exposure", "label_zh": "辅助手：暴露欠佳 / 需重新调整"},
        {"code": "traction_injury_bleeding", "label_zh": "辅助手：牵拉不当致撕裂或出血（高危）"},
    ],
}

# Procedure JSON packs and the L3 ontology name some items differently. Each pack code maps to the
# L3 code(s) offered as "common" buttons; codes that are identical in both need no entry.
# An empty tuple means the L3 ontology deliberately has no counterpart.
PACK_TO_L3_CODES: dict[str, dict[str, tuple[str, ...]]] = {
    "instruments": {
        "hook": ("electrocautery_hook",),
        "bipolar": ("bipolar_forceps",),
        "clipper": ("clip_applier",),
        "linear_stapler": ("stapler",),
        "circular_stapler": ("stapler",),
        "irrigator": ("suction_irrigation",),
        "specimen_bag_introducer": ("retrieval_device",),
        "gauze_or_sponge": (),  # A material, offered as a target instead.
    },
    "verbs": {
        "dissect": ("blunt_dissect", "energy_dissect"),
        "seal_divide": ("energy_dissect",),
        "suture": ("needle_drive", "pull_suture", "tie_knot"),
        "knot": ("tie_knot",),
        "extract": ("retrieve",),
        "compress_hemostasis": ("compress",),
        "apply_anti_adhesion": ("place_material",),
        "insert_trocar": (),
        "remove_trocar": (),
    },
    "targets": {
        "blood_vessel": ("artery", "vein"),
        "hepatic_artery": ("artery",),
        "splenic_artery": ("artery",),
        "splenic_vein": ("vein",),
        "short_gastric_vessels": ("artery", "vein"),
        "left_gastric_artery": ("major_gi_vessel",),
        "left_gastric_vein": ("major_gi_vessel",),
        "right_gastroepiploic_artery": ("major_gi_vessel",),
        "right_gastroepiploic_vein": ("major_gi_vessel",),
        "ima": ("major_gi_vessel",),
        "imv": ("major_gi_vessel",),
        "ica": ("major_gi_vessel",),
        "icv": ("major_gi_vessel",),
        "mca": ("major_gi_vessel",),
        "renal_artery": ("renal_vessels",),
        "renal_vein": ("renal_vessels",),
        "appendiceal_artery": ("mesoappendix",),
        "fluid": ("blood_fluid",),
        "abdominal_wall_cavity": ("abdominal_wall",),
        "liver": ("liver_bed", "liver_parenchyma"),
        "gut": ("jejunum_ileum", "duodenum"),
        "jejunum": ("jejunum_ileum",),
        "cecum": ("colon",),
        "mesocolon": ("mesocolon_mesorectum",),
        "mesorectum": ("mesocolon_mesorectum",),
        "pancreas_capsule": ("pancreas",),
        "pancreas_tail": ("pancreas",),
        "lymph_node_tissue": ("lymph_node",),
        "common_opening": ("anastomosis",),
        "renal_tumor": ("tumor_lesion",),
        "gerota_fascia": ("fascia_plane",),
        "specimen_bag": ("retrieval_bag",),
        "gauze_or_sponge": ("gauze",),
        "trocar": (),
    },
}

# Some packs describe two instruments in one entry, e.g. "无损伤抓钳/肠钳/分离钳".
APPEARANCE_EXTRA_INSTRUMENTS: tuple[tuple[str, str], ...] = (("分离钳", "dissector"), ("LigaSure", "ligasure"))

# Verbs shown first once an instrument is chosen. This only orders the buttons: every other verb
# stays available under "更多". It covers all instrument-verb pairs in the CholecT50 triplet list;
# the remaining entries are a draft for surgeons to confirm.
L3_INSTRUMENT_VERBS: dict[str, list[str]] = {
    "grasper": ["grasp", "retract", "blunt_dissect", "compress", "wipe", "place_material", "pull_suture", "pack", "retrieve"],
    "dissector": ["blunt_dissect", "grasp", "retract", "energy_dissect", "coagulate", "pull_suture"],
    "electrocautery_hook": ["energy_dissect", "coagulate", "cut", "blunt_dissect", "retract"],
    "bipolar_forceps": ["coagulate", "energy_dissect", "blunt_dissect", "grasp", "retract"],
    "ultrasonic_shears": ["energy_dissect", "cut", "coagulate", "blunt_dissect", "grasp"],
    "ligasure": ["energy_dissect", "cut", "coagulate", "blunt_dissect", "grasp"],
    "scissors": ["cut", "blunt_dissect", "energy_dissect", "coagulate"],
    "clip_applier": ["clip", "unclip"],
    "stapler": ["staple"],
    "tacker_stapler": ["staple"],
    "needle_holder": ["needle_drive", "pull_suture", "tie_knot", "grasp"],
    "suction_irrigation": ["aspirate", "irrigate", "blunt_dissect", "retract", "compress"],
    "choledochoscope": ["explore_extract_stone"],
    "stone_basket": ["explore_extract_stone"],
    "vascular_clamp": ["clamp_unclamp"],
    "retrieval_device": ["pack", "retrieve"],
}
COMMON_L3_ONTOLOGY["instrument_verbs"] = L3_INSTRUMENT_VERBS


def l3_common_codes(raw: dict[str, Any]) -> dict[str, list[str]]:
    """Return the L3 instruments, verbs and targets that a procedure pack uses, in pack order."""
    common: dict[str, list[str]] = {}
    for kind, aliases in PACK_TO_L3_CODES.items():
        known = {item["code"] for item in COMMON_L3_ONTOLOGY[kind]}
        codes: list[str] = []
        for item in raw.get(kind) or []:
            name = str(item.get("name") if isinstance(item, dict) else item)
            codes += aliases.get(name, (name,))
            if kind == "instruments" and isinstance(item, dict):
                codes += [code for word, code in APPEARANCE_EXTRA_INSTRUMENTS if word in str(item.get("appearance"))]
        common[kind] = [code for code in dict.fromkeys(codes) if code in known]
    return common


SAFETY_CHECK_OPTIONS: list[dict[str, str]] = [
    {"code": "not_applicable", "label_zh": "本段不涉及安全视野判定"},
    {"code": "in_progress", "label_zh": "正在解剖显露中（尚未完全确认）"},
    {"code": "achieved", "label_zh": "已达成（安全标志明确，可进入不可逆离断）"},
    {"code": "not_achieved_risk", "label_zh": "未达成 / 存在解剖粘连或变异高风险"},
]

SPECIALTY_CLINICAL_EXPERIENCE_DEFAULTS: dict[str, dict[str, Any]] = {
    "肝胆外科": {
        "safety_check_label_zh": "CVS 关键安全视野是否达成",
        "landmarks": ["胆囊后三角疏松间隙", "胆囊前三角", "胆囊颈/哈特曼袋", "胆囊板", "Rouvière沟", "十二指肠上缘", "肝总管汇合处"],
        "risk_structures": ["肝总管", "右肝管", "胆总管", "右肝动脉", "门静脉", "十二指肠", "肝床迷走胆管/血管"],
    },
    "肝胆胰外科": {
        "safety_check_label_zh": "主要出入肝/脾血管及胆胰管安全边界确认",
        "landmarks": ["第一肝门", "Glisson肝蒂分叉", "肝静脉主干走行", "胰尾边界", "术中超声肿瘤切缘"],
        "risk_structures": ["下腔静脉", "门静脉主干", "肝静脉撕裂大出血", "主胆管/左右肝管", "胰尾实质", "胃壁热损伤"],
    },
    "胃肠外科": {
        "safety_check_label_zh": "筋膜平面 / 关键血管与吻合口安全确认",
        "landmarks": ["胰腺上缘被膜", "胃左血管根部", "Toldt融合筋膜间隙", "盆筋膜脏壁层", "肠系膜下动脉根部(IMA)"],
        "risk_structures": ["胰腺实质损伤", "肝总/脾动脉", "副/替代肝左动脉", "输尿管", "盆自主神经丛", "十二指肠残端/吻合口血运"],
    },
    "普外科": {
        "safety_check_label_zh": "根部血管与邻近肠管安全确认",
        "landmarks": ["盲肠结肠带汇合点", "阑尾根部与盲肠壁交界", "阑尾动脉主干"],
        "risk_structures": ["盲肠壁热损伤/穿孔", "回肠末端", "右侧输尿管/髂血管"],
    },
    "普外科 / 疝与腹壁": {
        "safety_check_label_zh": "肌耻骨孔显露与危险/疼痛三角避让确认",
        "landmarks": ["腹壁下血管", "Cooper韧带(耻骨梳韧带)", "精索/输精管腹壁化平面", "Retzius/Bogros间隙"],
        "risk_structures": ["髂外动静脉(危险三角)", "股外侧皮神经/生殖股神经(疼痛三角)", "输精管", "膀胱壁", "死亡冠血管"],
    },
    "泌尿外科": {
        "safety_check_label_zh": "肾蒂动静脉与集合系统安全边界确认",
        "landmarks": ["腰大肌前缘平面", "Gerota筋膜", "肾动脉/肾静脉分叉", "肿瘤假包膜边界"],
        "risk_structures": ["肾静脉/下腔静脉", "副肾动脉", "肾上腺", "输尿管", "集合系统漏尿", "腹膜/肠管"],
    },
    "妇科": {
        "safety_check_label_zh": "下推膀胱与双侧输尿管安全距离确认",
        "landmarks": ["膀胱子宫反折腹膜", "举宫杯阴道穹窿缘", "子宫动脉上行支", "盆壁输尿管走行"],
        "risk_structures": ["双侧输尿管热损伤", "膀胱后壁", "直肠前壁", "髂内血管分支"],
    },
    "通用 / 跨专科兜底": {
        "safety_check_label_zh": "关键解剖安全视野 / 安全边界是否达成",
        "landmarks": ["目标器官解剖边界", "主要供应血管蒂", "疏松筋膜分离间隙", "邻近标志脏器"],
        "risk_structures": ["主干动脉/静脉", "邻近空腔脏器(肠管/胃/膀胱)", "重要管道(胆管/输尿管)", "重要神经丛"],
    },
}


# Preferred display order for studio selector (any new user-added JSON packs appear automatically after these)
PREFERRED_PACK_ORDER: list[str] = [
    "generic_laparoscopy",
    "lc_lcbde",
    "hospital_lc",
    "appendectomy",
    "hernia_repair",
    "hepatectomy",
    "splenectomy",
    "gastrectomy_v04",
    "colorectal_v04",
    "nephrectomy",
    "hysterectomy",
]


def _compose_pack_l2_events(extra_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Combine 14 Universal state-transition L2 events + pack-specific specialty events."""
    merged: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for ev in UNIVERSAL_L2_KEY_EVENTS:
        item = dict(ev)
        merged.append(item)
        seen_ids.add(item["id"])
    for ev in extra_events:
        eid = str(ev.get("id") or "").strip()
        if not eid or eid in seen_ids:
            continue
        item = dict(ev)
        item.setdefault("group_zh", "专科特化事件")
        merged.append(item)
        seen_ids.add(eid)
    return merged


def _compose_pack_l2_presets(pack_id: str, extra_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build 10 procedure-tailored quick-drop L2 buttons with context-aware hotkeys 1-9, 0."""
    base = PACK_L2_QUICK_PRESETS.get(pack_id) or PACK_L2_QUICK_PRESETS["generic_laparoscopy"]
    presets = [dict(p, defaults=dict(p.get("defaults") or {})) for p in base]
    hotkeys = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"]
    for idx, pr in enumerate(presets):
        pr["shortcut"] = hotkeys[idx] if idx < len(hotkeys) else ""
    return presets


def _convert_json_pack_to_studio(raw: dict[str, Any]) -> dict[str, Any]:
    """Convert a unified benchmark/schemas/procedure_packs/*.json file into Annotation Studio format."""
    pack_id = str(raw["pack_id"])
    studio = raw.get("studio_meta") or {}
    phase_ui_map = studio.get("phase_ui") or {}
    high_res_codes = list((raw.get("video_profile") or {}).get("high_res_phase_codes") or [])

    # Synthesize pools automatically if a newly added JSON pack omits studio_meta
    default_inst_pool = [
        str(i.get("appearance") or i.get("name")) for i in (raw.get("instruments") or []) if isinstance(i, dict)
    ]
    default_anat_pool = [str(t) for t in (raw.get("targets") or []) if isinstance(t, str)]

    anatomy_pool = list(studio.get("anatomy_pool_zh") or default_anat_pool)
    instrument_pool = list(studio.get("instrument_pool_zh") or default_inst_pool)
    finding_pool = list(
        studio.get("finding_pool_zh")
        or [
            "粘连明显",
            "解剖变异",
            "活动性出血",
            "止血完成",
            "冲洗吸引术野",
            "标本装袋取出",
            "放置引流管",
            "复查无出血无渗漏",
        ]
    )

    studio_phases: list[dict[str, Any]] = []
    for idx, ph in enumerate(raw.get("phases") or []):
        code = str(ph["code"])
        ui = phase_ui_map.get(code) or {}
        name_zh = str(ph.get("name_zh") or ph.get("en_name") or code)
        short_zh = str(ui.get("short_zh") or f"P{idx + 1} {name_zh[:6]}")
        color = str(ui.get("color") or DEFAULT_PHASE_PALETTE[idx % len(DEFAULT_PHASE_PALETTE)])
        studio_phases.append(
            {
                "code": code,
                "name_zh": name_zh,
                "short_zh": short_zh,
                "color": color,
                "definition_zh": str(ph.get("definition") or ph.get("definition_zh") or ""),
                "recommended_anatomy": list(ui.get("recommended_anatomy") or anatomy_pool[:6]),
                "recommended_instruments": list(ui.get("recommended_instruments") or instrument_pool[:6]),
                "recommended_findings": list(ui.get("recommended_findings") or finding_pool[:5]),
                "hallucination_traps": list(ui.get("hallucination_traps") or raw.get("clinical_kb_notes") or [])[:3],
            }
        )
    studio_phases.append(dict(COMMON_OTHER_SURGICAL_PHASE))
    studio_phases.append(dict(COMMON_NON_SURGICAL_PHASE))

    extra_l2 = list(studio.get("extra_l2_events") or [])
    key_events = _compose_pack_l2_events(extra_l2)
    l2_quick_presets = _compose_pack_l2_presets(pack_id, extra_l2)
    specialty_zh = str(studio.get("specialty_zh") or "通用 / 跨专科兜底")
    exp_defaults = SPECIALTY_CLINICAL_EXPERIENCE_DEFAULTS.get(
        specialty_zh, SPECIALTY_CLINICAL_EXPERIENCE_DEFAULTS["通用 / 跨专科兜底"]
    )

    return {
        "pack_id": pack_id,
        "procedure_code": str(raw.get("procedure_code") or f"laparoscopic_{pack_id}"),
        "specialty_zh": specialty_zh,
        "name_zh": str(raw.get("procedure_name_zh") or pack_id),
        "short_zh": str(studio.get("short_name_zh") or raw.get("procedure_name_zh") or pack_id),
        "short_name_zh": str(studio.get("short_name_zh") or raw.get("procedure_name_zh") or pack_id),
        "description_zh": "；".join(raw.get("clinical_kb_notes") or [])[:180]
        or str(raw.get("procedure_name_en") or ""),
        "default_target_groups": list(studio.get("default_target_groups") or ["通用解剖", "通用耗材/介质"]),
        "l3_common": l3_common_codes(raw),
        "high_risk_phase_codes": high_res_codes,
        "anatomy_pool": anatomy_pool,
        "instrument_pool": instrument_pool,
        "finding_pool": finding_pool,
        "finding_presets": finding_pool,
        "safety_check_label_zh": str(studio.get("safety_check_label_zh") or exp_defaults["safety_check_label_zh"]),
        "landmark_pool": list(studio.get("landmark_pool") or exp_defaults["landmarks"]),
        "risk_structure_pool": list(studio.get("risk_structure_pool") or exp_defaults["risk_structures"]),
        "key_events": key_events,
        "l2_quick_presets": l2_quick_presets,
        "phases": studio_phases,
        "source_file": f"benchmark/schemas/procedure_packs/{pack_id}.json",
    }


def load_studio_packs() -> dict[str, dict[str, Any]]:
    """Dynamically load all clinical procedure packs from benchmark/schemas/procedure_packs/*.json."""
    raw_by_id: dict[str, dict[str, Any]] = {}
    if PROCEDURE_PACKS_DIR.exists():
        for path in sorted(PROCEDURE_PACKS_DIR.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            pid = str(raw.get("pack_id") or path.stem)
            # Exclude public CholecT50 benchmark-only pack from clinical studio dropdown unless explicitly wanted
            if pid == "cholect50_lc":
                continue
            raw_by_id[pid] = raw

    ordered: dict[str, dict[str, Any]] = {}
    for pid in PREFERRED_PACK_ORDER:
        if pid in raw_by_id:
            ordered[pid] = _convert_json_pack_to_studio(raw_by_id.pop(pid))
    for pid in sorted(raw_by_id.keys()):
        ordered[pid] = _convert_json_pack_to_studio(raw_by_id[pid])
    return ordered


def get_all_packs() -> dict[str, Any]:
    packs = load_studio_packs()
    default_id = "lc_lcbde" if "lc_lcbde" in packs else ("generic_laparoscopy" if "generic_laparoscopy" in packs else next(iter(packs)))
    return {
        "packs": packs,
        "default_pack_id": default_id,
        "universal_key_events": UNIVERSAL_L2_KEY_EVENTS,
        "l2_attribute_ontology": L2_ATTRIBUTE_ONTOLOGY,
        "legacy_l2_type_map": LEGACY_L2_TYPE_MAP,
        "l1_relation_verbs": L1_RELATION_VERBS_ZH,
        "safety_check_options": SAFETY_CHECK_OPTIONS,
        "clinical_difficulty_scales": CLINICAL_DIFFICULTY_SCALES,
        "l3_ontology": COMMON_L3_ONTOLOGY,
        "packs_source_dir": str(PROCEDURE_PACKS_DIR),
    }
