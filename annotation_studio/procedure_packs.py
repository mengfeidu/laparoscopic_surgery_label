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


# 9 Universal ATOMIC L2 key events shared across ALL laparoscopic procedures
# (1 event_code = 1 unambiguous clinical instant; procedure packs append specialty events on top)
UNIVERSAL_L2_KEY_EVENTS: list[dict[str, Any]] = [
    {"id": "clip_applied", "category": "irreversible", "label_zh": "施夹释放", "color": "#ec4899", "hint": "单枚钛夹 / Hem-o-lok 闭合释放瞬间"},
    {"id": "vessel_duct_cut", "category": "irreversible", "label_zh": "血管/管道离断", "color": "#f43f5e", "hint": "剪刀/能量器械切断血管或重要管道瞬间"},
    {"id": "stapler_fire", "category": "irreversible", "label_zh": "吻合器击发", "color": "#d946ef", "hint": "直线/管型切割吻合器闭合击发完成瞬间"},
    {"id": "bleeding_onset", "category": "risk", "label_zh": "活动性出血开始", "color": "#ef4444", "hint": "可见新发明显出血/喷血起始时刻"},
    {"id": "hemostasis_done", "category": "risk", "label_zh": "止血完成", "color": "#f97316", "hint": "电凝/钳夹/缝扎/压迫后活动性出血停止时刻"},
    {"id": "specimen_pack", "category": "specimen", "label_zh": "标本入袋", "color": "#8b5cf6", "hint": "离体标本主动越过取物袋开口进入袋内峰值瞬间 (pack)"},
    {"id": "specimen_extract", "category": "specimen", "label_zh": "标本取出体外", "color": "#a855f7", "hint": "标本/取物袋经戳孔或切口取出体外完成瞬间 (extract)"},
    {"id": "drain_placed", "category": "material", "label_zh": "引流管放置就位", "color": "#14b8a6", "hint": "腹腔/盆腔/术区引流管放置到位瞬间"},
    {"id": "intraop_adverse_event", "category": "risk", "label_zh": "术中意外损伤/穿孔/漏", "color": "#eab308", "hint": "脏器穿孔、胆汁/肠液漏、热损伤或其他术中不良事件瞬间"},
]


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
        {"code": "hepatic_vein", "label_zh": "肝静脉 (hepatic_vein)", "group": "肝胆胰"},
        {"code": "portal_vein", "label_zh": "门静脉 (portal_vein)", "group": "肝胆胰"},
        {"code": "spleen", "label_zh": "脾脏 (spleen)", "group": "肝胆胰"},
        {"code": "splenic_hilum", "label_zh": "脾门/脾蒂 (splenic_hilum)", "group": "肝胆胰"},
        {"code": "pancreas", "label_zh": "胰腺/胰尾 (pancreas)", "group": "肝胆胰"},
        # 5. GI / Appendectomy (胃肠)
        {"code": "stomach", "label_zh": "胃壁 (stomach)", "group": "胃肠"},
        {"code": "duodenum", "label_zh": "十二指肠 (duodenum)", "group": "胃肠"},
        {"code": "jejunum_ileum", "label_zh": "小肠/空肠/回肠 (jejunum_ileum)", "group": "胃肠"},
        {"code": "appendix", "label_zh": "阑尾 (appendix)", "group": "胃肠"},
        {"code": "mesoappendix", "label_zh": "阑尾系膜/动脉 (mesoappendix)", "group": "胃肠"},
        {"code": "colon", "label_zh": "结肠/盲肠 (colon)", "group": "胃肠"},
        {"code": "rectum", "label_zh": "直肠 (rectum)", "group": "胃肠"},
        {"code": "mesocolon_mesorectum", "label_zh": "结直肠系膜 (mesocolon_mesorectum)", "group": "胃肠"},
        {"code": "major_gi_vessel", "label_zh": "胃肠主干血管(IMA/胃左等) (major_gi_vessel)", "group": "胃肠"},
        # 6. Hernia & Abdominal Wall (疝与腹壁)
        {"code": "hernia_sac", "label_zh": "疝囊 (hernia_sac)", "group": "疝与腹壁"},
        {"code": "cooper_ligament", "label_zh": "Cooper 韧带 (cooper_ligament)", "group": "疝与腹壁"},
        {"code": "spermatic_cord", "label_zh": "精索/输精管 (spermatic_cord)", "group": "疝与腹壁"},
        {"code": "inferior_epigastric_vessels", "label_zh": "腹壁下血管 (inferior_epigastric_vessels)", "group": "疝与腹壁"},
        # 7. Urology & Gynecology (泌尿妇科)
        {"code": "kidney", "label_zh": "肾脏 (kidney)", "group": "泌尿妇科"},
        {"code": "renal_vessels", "label_zh": "肾动静脉 (renal_vessels)", "group": "泌尿妇科"},
        {"code": "ureter", "label_zh": "输尿管 (ureter)", "group": "泌尿妇科"},
        {"code": "bladder", "label_zh": "膀胱 (bladder)", "group": "泌尿妇科"},
        {"code": "uterus", "label_zh": "子宫/宫颈 (uterus)", "group": "泌尿妇科"},
        {"code": "uterine_artery", "label_zh": "子宫动静脉 (uterine_artery)", "group": "泌尿妇科"},
        {"code": "ovary_tube", "label_zh": "卵巢/输卵管 (ovary_tube)", "group": "泌尿妇科"},
        {"code": "vaginal_cuff", "label_zh": "阴道穹窿/残端 (vaginal_cuff)", "group": "泌尿妇科"},
        # 8. Controlled Fallback
        {"code": "other_anatomy", "label_zh": "其他解剖结构（须在细节栏写明） (other_anatomy)", "group": "扩展兜底"},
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
    """Combine Universal 9 atomic L2 events + pack-specific specialty events, assigning hotkeys 1-9, 0."""
    # Place specialty irreversible/biliary events high in hotkey priority alongside universal core
    merged: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    # Keep universal core first, then append specialty events without duplicates
    for ev in UNIVERSAL_L2_KEY_EVENTS:
        item = dict(ev)
        merged.append(item)
        seen_ids.add(item["id"])
    for ev in extra_events:
        eid = str(ev.get("id") or "").strip()
        if not eid or eid in seen_ids:
            continue
        item = dict(ev)
        merged.append(item)
        seen_ids.add(eid)

    hotkeys = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"]
    for idx, ev in enumerate(merged):
        ev["shortcut"] = hotkeys[idx] if idx < len(hotkeys) else ""
    return merged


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
        "high_risk_phase_codes": high_res_codes,
        "anatomy_pool": anatomy_pool,
        "instrument_pool": instrument_pool,
        "finding_pool": finding_pool,
        "finding_presets": finding_pool,
        "safety_check_label_zh": str(studio.get("safety_check_label_zh") or exp_defaults["safety_check_label_zh"]),
        "landmark_pool": list(studio.get("landmark_pool") or exp_defaults["landmarks"]),
        "risk_structure_pool": list(studio.get("risk_structure_pool") or exp_defaults["risk_structures"]),
        "key_events": key_events,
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
        "l1_relation_verbs": L1_RELATION_VERBS_ZH,
        "safety_check_options": SAFETY_CHECK_OPTIONS,
        "l3_ontology": COMMON_L3_ONTOLOGY,
        "packs_source_dir": str(PROCEDURE_PACKS_DIR),
    }
