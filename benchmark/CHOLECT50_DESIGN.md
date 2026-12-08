# CholecT50 模式 Benchmark 架构与评分细则设计文档

本文档定义在现有腹腔镜手术视频标注 Benchmark 大框架下新增 **`cholect50` 模式** 的整体架构、数据规范、输入输出契约及双轨评分细则，用于面向 **Agent / VLM 工作流** 评测公开细粒度手术动作数据集 `/aifs4su/hansirui_3rd/zhourui/medical_dataset/CholecT50/CholecT50`（Release 2.0）。

> [!NOTE]
> **与原有 `clinical` 模式完全兼容并列**：原医院专家精细备注数据集（如 `case_255`）继续以默认 `clinical` 模式运行（`0.4 × S_temporal + 0.6 × S_clinical`）；面向具有逐秒三元组真值的 CholecT50，则通过 `--mode cholect50`（或由 `gt_case.json` 自动识别）切换为 **`0.4 × S_temporal + 0.6 × S_action`**，将**宏观阶段（Phase）**与**细微动作（Action）**彻底解耦分开评测。

---

## 一、设计定位与双模式架构总览

### 1.1 双模式对照

| 维度 | `clinical` 模式（既有，保留不变） | `cholect50` 模式（新增） |
|---|---|---|
| **适用数据集** | 医院外科专家自标病例（如 `case_255`） | 公开细粒度动作数据集 `CholecT50`（50 例全集） |
| **真值特征** | 专家分阶段起止秒 + 丰富临床备注，无逐秒原子三元组 | 1 Hz 逐秒 7 阶段 + 100 类 `<I, V, T>` 并发三元组，无自然语言备注 |
| **数据划分策略** | 全集统一评测（不设小集双轨） | **不划分训练/测试集**，50 台全部作为公开 Agent 评测池（支持单台/子集/全量） |
| **模块一（40%）** | `S_temporal`：宏观 8 阶段边界、防碎片化与流程顺序 | `S_temporal`：宏观 7 阶段边界、防碎片化与流程顺序（同一算法内核） |
| **模块二（60%）** | `S_clinical`：四槽位关系绑定 + 自洽 $\alpha_k$ + 幻觉红线 Judge | **`S_action`：`<I, V, T>` 三元组精确匹配 + 区间定位 + 分量解耦 + 确定性幻觉惩罚（替代 `S_clinical`，并独立报告 `S_hallucination`）** |
| **被测输出字段** | `phases[]`（+ 可选 `key_events[]`） | `phases[]`（宏观单标签）+ **`actions[]`**（细微多标签并发，彻底分开） |
| **Action 输入路径** | 不适用 | 支持 **`numeric`（数字 ID 零 LLM 直评）** 与 **`text`（三字段文本先转数字落盘 `converted_pred_case.json` 再走同一算分器）** |
| **词表约束原则** | 不强制闭集词表，允许教材/指南与术式名先验 | **同样不强制闭集词表**；支持直接输出数字 ID，也支持结构化三字段中英文（由前置转换器映射后进纯确定性算分） |

---

### 1.2 图 1：CholecT50 模式三层解耦架构

```mermaid
flowchart TD
    subgraph L1["第一层：CholecT50 离线真值适配与隔离层"]
        RAW["CholecT50 Release 2.0\n(videos/*.png 1fps + labels/*.json)"]
        SPEC["schemas/phase_taxonomy.json (7阶段)\n+ schemas/cholect50_spec.json (6I/10V/15T/100IVT)"]
        IMP["import_cholect50.py\n(软链接挂接 PNG 零拷贝 + 合并阶段区间)"]
        PUB["公开脱敏视图\nframes_1hz/*.png + 脱敏清单(无标签) + 术式先验"]
        VAULT["隔离真值库 (严禁被测系统读取)\ngt_case.json + gt_frames_1hz.jsonl(phase/triplet真值)"]

        RAW --> IMP
        SPEC --> IMP
        IMP --> PUB
        IMP --> VAULT
    end

    subgraph L2["第二层：黑盒被测 Agent / VLM 系统层"]
        KB["可选外部知识 (医学教材 / 手术指南 / 工具记忆)"]
        AGENT["任意被测 Agent / VLM 工作流\n(不强制闭集词表，不划分 train/test)"]
        PRED["pred_case.json\nphases[] (宏观阶段) + actions[] (细微三元组动作)"]

        PUB --> AGENT
        KB --> AGENT
        AGENT --> PRED
    end

    subgraph L3["第三层：双轨自动化评测层 (evaluate.py --mode cholect50)"]
        PGATE["Phase 轨门禁\n(时间清洗 + 重叠裁剪 -> 单标签序列)"]
        PMAP["Phase 标准化归类\n(分块映射至 CholecT50 7阶段, 跳过自带标准码)"]
        TCALC["Python 确定性时序计算\nS_temporal (Macro-F1@±5s / Seg-F1@25 / EditScore)"]

        AGATE["Action 轨并发门禁\n(保留多器械并发重叠, 校验数字或三字段格式)"]
        ACONV["模式2 前置转换器 (text -> numeric)\n同义词查表 + 去重缓存LLM, 落盘 converted_pred_case.json"]
        ACALC["纯 Python 确定性三元组核心算分\nS_action_raw (IVT/Seg/分量) + 确定性幻觉检测 (H_C1/H_C2/H_C3)"]

        OUT["并列输出 S_overall + S_temporal + S_action + S_hallucination\n-> eval_report.json + eval_summary.md + eval_scores.png"]

        PRED --> PGATE --> PMAP --> TCALC --> OUT
        SPEC --> PMAP
        VAULT --> TCALC

        PRED --> AGATE
        AGATE -->|"模式1 numeric (0 LLM)"| ACALC
        AGATE -->|"模式2 text (三字段文本)"| ACONV --> ACALC
        SPEC --> ACONV
        SPEC --> ACALC
        VAULT --> ACALC
        ACALC --> OUT
    end
```

---

### 1.3 图 2：单病例与多视频算分数据流

```mermaid
flowchart LR
    P_IN["pred_case.json -> phases[]"]
    P_G["单标签互斥清洗 (裁剪重叠, 空白记 UNLABELED)"]
    P_M["1 Hz 逐秒投影 -> Macro-F1@±5s (0.5) + Seg-F1@25 (0.3) + EditScore (0.2)"]
    TS["S_temporal (权重 0.4)"]

    A_IN["pred_case.json -> actions[]"]
    A_G["多标签并发清洗 (保留重叠) -> numeric 直通 或 text 转数字落盘"]
    A_M["统一数字三元组 0-93 -> Macro-F1_IVT (0.5) + Action-Seg-F1@25 (0.3) + Mean F1_I,V,T (0.2)"]
    A_H["确定性高危幻觉 (H_C1/H_C2/H_C3) -> 扣分系数 max(0, 1 - 0.5 * H_rate) & 独立报告 S_hallucination"]
    AS["S_action (权重 0.6)"]

    AGG["跨视频等权均值 ± 标准差 (评测多台时)"]
    FINAL["综合总分 S_overall = 0.4 * S_temporal + 0.6 * S_action (并列汇报 S_hallucination)"]

    P_IN --> P_G --> P_M --> TS --> FINAL
    A_IN --> A_G --> A_M --> A_H --> AS --> FINAL
    FINAL --> AGG
```

---

## 二、CholecT50 本地数据特性与标准化导入规范

### 2.1 本地 CholecT50（Release 2.0）实测档案

通过对 `/aifs4su/hansirui_3rd/zhourui/medical_dataset/CholecT50/CholecT50` 全量 50 份 JSON 与图像核查，实际数据特性如下：

| 项目 | 实测结果 | 对 Benchmark 设计的影响 |
|---|---|---|
| **病例/视频总数** | `50` 台完整胆囊切除术（`VID01`–`VID111`），无分段 `.mp4` | 全部导入 `cholect50` 评测池，并内置标准 `train(35) / val(5) / test(10)` 划分；通过 `--split` 一键对齐全量或子集评测 |
| **帧率与总帧数** | 统一 `fps = 1`（PNG），共 `100,863` 帧（单台 `740`–`3946` 帧，均值 `33.6` 分钟） | 评测时序与抽帧必须按 `sampling_hz = 1` 解耦，严禁沿用 `5 Hz` 硬编码 |
| **图像分辨率** | 47 例为 `854×480`，3 例为 `1920×1080`；腹腔外隐私画面涂为纯黑 `RGB(0,0,0)` | 脱敏清单逐帧记录真实 `width × height`；基线/Agent 应能安全跳过纯黑隐私帧 |
| **阶段标注特点** | 逐秒单标签 `phase_id ∈ {0..6}`，**50/50 严格单调递增、0 次回跳**（每台 6–7 段） | `EditScore` 与 `Segmental F1@25` 极适合检查 Agent 阶段滑窗过切抖动与乱序 |
| **动作三元组特点** | 共 `161,988` 条实例；`54,315` 帧为多器械并发；`11,061` 帧为空操作（`triplet=-1`） | Action 轨绝不能裁掉时间重叠；默认主指标需过滤无意义空动作，防止刷分 |
| **三元组构成** | `100` 类：`0–93`（94 类 `<I, V, T>` 有效操作）+ `94–99`（6 类 `null_verb/null_target` 静止器械） | 主指标聚焦 `0–93` 有效操作三元组；`94–99` 器械静止仅纳入分量器械评估或诊断项 |
| **空间边界框** | Release 2.0 中所有 `bbox` 字段全为 `-1`（`0` 个有效框） | 不设空间框 IoU 评分；重点做时间定位 + 语义/关系精确匹配 |

### 2.2 零拷贝目录布局与真值隔离边界

导入脚本 `import_cholect50.py` 在不复制 10 万余张原始 PNG 的前提下，通过符号链接构建与现有 `gt_formatted/` 同构的目录：

```text
benchmark/
├── schemas/
│   ├── phase_taxonomy.json         # 新增 procedure: cholect50_cholecystectomy (7 阶段)
│   └── cholect50_spec.json         # 新增: 6 器械 / 10 动词 / 15 目标 / 100 三元组与同义词基表
└── gt_formatted/
    ├── dataset_index.json          # 收录 case_id="cholect50" (benchmark_mode="cholect50", sampling_hz=1)
    └── cholect50/
        ├── frames_1hz/             # [公开脱敏] VID01..VID111 -> 软链接指向源 PNG 目录
        ├── gt_case.json            # [隔离真值] 50 视频元信息 + 自动聚合的 339 个阶段连续区间
        └── gt_frames_1hz.jsonl     # [混合清单] 白名单 6 字段可供被测系统读取；phase/triplet 列严禁读取
```

- **被测系统可见白名单字段**（从 `gt_frames_1hz.jsonl` 读取）：
  `video_id`、`sample_idx`、`image_path`、`width`、`height`、`local_sec`（与 `dataset_index.json` 中的术式名称先验 `procedure_name_zh`）。
- **严禁被测系统读取的黑名单**：
  源目录 `/aifs4su/hansirui_3rd/zhourui/medical_dataset/CholecT50/` 中的 `labels/*.json`、`gt_case.json`、`gt_frames_1hz.jsonl` 中的 `phase_id` / `standard_phase_code` / `triplets`，以及 `benchmark/schemas/phase_taxonomy.json`（不强制闭集词表）。

### 2.3 标准数据划分控制（`--split` 全量 vs Validation / Test 对齐）

为方便与 CholecT50 既有论文及外部方法（如 Rendezvous 35/5/10 协议）直接横向对齐，[cholect50_spec.json](file:///aifs4su/hansirui_3rd/zhourui/laparoscopic_surgery_label/benchmark/schemas/cholect50_spec.json) 的 `splits` 字段固化了标准划分，可在 `run_baseline.py` 与 `evaluate.py` 中直接通过 `--split` 控制评测子集（与 `--videos` 互斥）：

| `--split` 取值（别名） | 视频数 | 视频编号 | 说明 |
|---|---:|---|---|
| `all`（`full`） | 50 | 全部 `VID01`–`VID111` | 全量 50 台评测 |
| `val`（`validation`） | 5 | `VID08`, `VID12`, `VID29`, `VID50`, `VID78` | 标准验证集（5 台） |
| `test` | 10 | `VID06`, `VID51`, `VID10`, `VID73`, `VID14`, `VID74`, `VID32`, `VID80`, `VID42`, `VID111` | 标准测试集（10 台） |
| `val_test`（`val+test`, `eval`） | 15 | 上述 `val` + `test` 合并 | 验证集 + 测试集联合评测（15 台） |
| `train` | 35 | 其余 35 台 | 仅训练集对照评测 |

使用示例：

```bash
# 仅在 Test (10 台) 上评测（即使 pred_case.json 包含全量 50 台结果，也只会精确抽取这 10 台打分）
.venv/bin/python benchmark/tools/evaluate.py \
  --case cholect50 \
  --pred path/to/pred_case.json \
  --split test \
  --out-dir benchmark/outputs/eval_test

# 在 Val + Test (15 台) 上运行基线（无需手写 15 个 --videos）
.venv/bin/python benchmark/tools/run_baseline.py \
  --case cholect50 --split val_test --emit-actions \
  --output benchmark/outputs/c50_val_test_baseline
```

---

## 三、被测系统输入输出契约（Phase 与 Action 彻底分离）

### 3.1 输入规范

1. 被测 Agent 仅从 `benchmark/gt_formatted/cholect50/` 读取脱敏后的 `frames_1hz/<VID>/*.png` 序列及脱敏时间戳坐标（`1 fps`，`sample_idx = 0, 1, 2, ...` 对应 `local_sec = 0.0, 1.0, 2.0, ...`），外加可选术式名称先验 `"腹腔镜胆囊切除术"`。
2. 被测 Agent 可自由使用任何外部医学教材、外科指南、RAG 知识库、时序记忆状态机或多轮反思流程；**系统提示词与输出均不受限于 CholecT50 的英文闭集词表**。

### 3.2 输出契约（`pred_case.json`）

在保持 `case_id`、`model_name`、`target_videos`、`phases[]`、`run_metadata` 完全向后兼容的前提下，新增平级数组 **`actions[]`**。`actions[]` 支持两种明确格式——**模式 1（数字 ID 格式 `numeric`）** 与 **模式 2（结构化三字段文本格式 `text`）**：

```json
{
  "schema_version": "1.1.0",
  "benchmark_mode": "cholect50",
  "case_id": "cholect50",
  "model_name": "my-surgical-agent-v2",
  "target_videos": ["VID01"],
  "phases": [
    {
      "video_id": "VID01",
      "start_sec": 0.0,
      "end_sec": 68.0,
      "phase_name_zh": "术野准备与显露",
      "description_zh": "进入腹腔建立术野，使用抓钳牵拉胆囊及大网膜以显露胆囊区。"
    }
  ],
  "actions": [
    {
      "video_id": "VID01",
      "start_sec": 682.0,
      "end_sec": 710.0,
      "instrument_id": 0,
      "verb_id": 0,
      "target_id": 0
    },
    {
      "video_id": "VID01",
      "start_sec": 695.0,
      "end_sec": 703.0,
      "triplet_id": 79,
      "confidence": 0.94
    },
    {
      "video_id": "VID01",
      "start_sec": 712.0,
      "end_sec": 718.0,
      "instrument": "剪刀",
      "verb": "剪断",
      "target": "胆囊管"
    }
  ],
  "run_metadata": {
    "input_mode": "frames_1hz",
    "prompt_tokens": 380000,
    "completion_tokens": 22000,
    "wall_time_sec": 185.0
  }
}
```

> [!IMPORTANT]
> **明确输入格式边界（不做自由长句抽取）**：Benchmark 的 `actions[]` 仅接受上述 **模式 1（数字 ID）** 或 **模式 2（已明确拆分 `instrument`、`verb`、`target` 三字段的结构化文本）**，不接受未拆字段的自然语言长句（如 `"用剪刀剪断胆囊管"`）。不符合上述两种结构化契约的记录将在门禁阶段直接丢弃。

#### `actions[]` 单条字段规范

| 字段 | 适用路径 | 必填要求 | 类型 | 说明 |
|---|---|---|---|---|
| `video_id` | 通用 | 必填 | `string` | 视频编号（如 `"VID01"`） |
| `start_sec` / `end_sec` | 通用 | 与 `sec` 二选一 | `number` | 动作持续区间 `[start_sec, end_sec)`（允许与同秒其他动作重叠） |
| `sec` | 通用 | 与起止区间二选一 | `number` | 若模型逐秒输出而非区间输出，填 `sec` 后门禁自动转为 `[sec, sec + 1.0)` |
| `triplet_id` | 模式 1 (`numeric`) | 模式 1 下与三整数 ID 二选一 | `int` | CholecT50 合法三元组编号 `0–99`（填 `-1` 表示空动作，不计入有效操作） |
| `instrument_id` / `verb_id` / `target_id` | 模式 1 (`numeric`) | 模式 1 下未传 `triplet_id` 时三者全必填 | `int` | 器械 `0–5`、动词 `0–9`、目标 `0–14`（支持填 `-1` 表示未知/缺项） |
| `instrument` / `verb` / `target` | 模式 2 (`text`) | 模式 2 下三者全必填 | `string` | 结构化拆分的器械、动作与解剖文本（支持任意中英文表述，严禁整句混写） |
| `confidence` | 通用 | 可选 | `number` | `[0, 1]` 置信度；省略时默认 `1.0`，提供时可额外计算对齐学术界的 `mAP_IVT` |

---

## 四、分轨合法性门禁（Dual-Track Validity Gate）

为解决宏观阶段与细微动作截然不同的互斥性，评测器将合法性门禁拆分为两条独立通道：

1. **Phase 轨门禁（单标签互斥清洗，沿用现有规则）**：
   - 过滤非法时间（`start_sec >= end_sec`、`NaN`/`Inf`）、越出 `[0, num_frames)` 范围段及空文本段；
   - 按 `start_sec` 排序后**裁剪相邻重叠区间**，确保每秒至多 1 个宏观阶段标签；
   - 有效帧上未被覆盖的时段记为 `UNLABELED`。
2. **Action 轨门禁（多标签并发清洗，严禁裁剪重叠）**：
   - 兼容 `[start_sec, end_sec)` 区间与单秒 `sec`（展开为 `[floor(sec), floor(sec) + 1.0)`），过滤时间倒挂或完全越界的条目，并将区间钳位至 `[0, num_frames)`；
   - **严格格式准入校验**：每条必须满足 **模式 1（有效 `triplet_id ∈ {-1, 0..99}` 或三个完整 `instrument_id ∈ {-1, 0..5}`、`verb_id ∈ {-1, 0..9}`、`target_id ∈ {-1, 0..14}`）** 或 **模式 2（`instrument`、`verb`、`target` 三字段均非空）**；越界整数或缺少任意字段的未拆句记录直接丢弃并计入 `invalid_actions_dropped`；
   - **完整保留同时刻重叠的动作预测**，原生支持双手/多器械并发（如左手抓钳牵拉 + 右手施夹器施夹）；
   - 将合法动作按半开区间投影到 1 Hz 整数秒索引 $t \in \{0, 1, \dots, T-1\}$（凡动作区间覆盖帧网格点 $t$，即视作在秒 $t$ 激活）；同一秒内映射到相同标准 `triplet_id` 的重复预测自动去重，仅保留最大 `confidence`。

---

## 五、模块一评分细则：宏观阶段时序分割分（$S_{\text{temporal}}$，0–100，权重 40%）

### 5.1 CholecT50 标准 7 阶段词表与临床边界

`phase_taxonomy.json` 中新增 `cholect50_cholecystectomy` 体系，定义如下：

| 标准阶段码 (`code`) | 英文原名 | 中文名称 | 临床判定边界（同时供评测器归类 Prompt 读取） |
|---|---|---|---|
| `C50_P0_preparation` | `preparation` | 术野准备与粘连显露 | 镜头进入腹腔至开始解剖胆囊三角前的牵拉、显露及周围轻度粘连分离（不含正式三角裸化） |
| `C50_P1_calot_triangle_dissection` | `carlot-triangle-dissection` | 胆囊三角解剖 | 游离胆囊前后三角、显露并裸化胆囊管及胆囊动脉（含途中的零星渗血电凝，不含血管/胆囊管夹闭或离断） |
| `C50_P2_clipping_and_cutting` | `clipping-and-cutting` | 管道夹闭与离断 | 对胆囊管或胆囊动脉实施施夹夹闭及剪刀/电钩离断，直至关键管道均完成处理 |
| `C50_P3_gallbladder_dissection` | `gallbladder-dissection` | 胆囊床游离切除 | 从肝脏胆囊床剥离游离胆囊主体直至胆囊完全脱离肝床 |
| `C50_P4_gallbladder_packaging` | `gallbladder-packaging` | 标本装袋 | 将已游离的离体胆囊装入取物袋内并收口固定（不含后续冲洗清理与拉出体外） |
| `C50_P5_cleaning_and_coagulation` | `cleaning-and-coagulation` | 术野清理与止血 | **成段的**冲洗吸引清理术野积血积液并对肝床/术野集中电凝止血（注：解剖过程中偶发点凝仍归原解剖阶段） |
| `C50_P6_gallbladder_extraction` | `gallbladder-extraction` | 标本取出体外 | 将装有胆囊的取物袋经腹壁戳孔拖出体外至撤镜收尾 |

### 5.2 阶段归类改进与算分公式

1. **动态规则与分块归类**：`canonicalize_predicted_phases` 从当前 `phase_taxonomy.json` 动态加载边界规则（不再写死 `P3/P4/P7`），且每批最多处理 **25–30 段**预测（Chunking），避免 30–65 分钟长视频触发 `max_tokens` 截断。
2. **时序算分公式（与 `clinical` 模式完全一致）**：在全 `1 Hz` 帧上计算：
   - **`Relaxed Macro-F1@±5s`**（权重 `0.5`）：在 GT 相邻阶段切换点 `±5s` 容差带内匹配前后任一阶段即算命中（`UNLABELED` 与 `OTHER` 不享容差），按实际出现类别宏平均；
   - **`Segmental F1@25`**（权重 `0.3`）：同类别连续区间以 $\text{tIoU} \ge 0.25$ 贪心 1 对 1 匹配，惩罚碎片过切；
   - **`EditScore`**（权重 `0.2`）：相邻去重后的状态转移序列归一化 Levenshtein 编辑相似度，检验阶段顺序是否单调合理。

$$S_{\text{temporal}} = 100 \times \left(0.5 \cdot \text{Macro-F1}_{\pm 5\text{s}} + 0.3 \cdot \text{Segmental F1@25} + 0.2 \cdot \text{EditScore}\right)$$

> **学术对标诊断项**：同步在报告 `diagnostics` 与 `temporal_metrics` 中输出无缓冲精确帧准确率 `strict_frame_acc`、类别宏平均交并比 **`phase_macro_jaccard`（mIoU）** 及 `unlabeled_ratio`，方便与 Cholec 阶段识别文献直接对比。

---

## 六、模块二评分细则：细微动作三元组分（$S_{\text{action}}$，0–100，权重 60%）

该模块完全替代原有的 `S_clinical`，采用**「输入适配与核心算分彻底解耦」**架构：无论前端接入数字预测还是三字段结构化文本，最终都汇入同一套 **100% 纯 Python 确定性核心算分引擎**。

### 6.1 三元组有效集合划分

根据本地 CholecT50 实测结构（`label_mapping.txt` 与 50 例 JSON 统计），100 类三元组明确划分为两类（另加 `-1` 无操作空帧）：
- **有效操作三元组集合 $\mathcal{T}_{\text{op}}$（ID `0–93`，共 94 类）**：具备明确交互动作（动词 $\notin \{\text{null\_verb}\}$、目标 $\notin \{\text{null\_target}\}$），是 `S_action` 主指标的核心评测范围。
- **静止/无目标器械态 $\mathcal{T}_{\text{null}}$（ID `94–99`，共 6 类）**：`{grasper, bipolar, hook, scissors, clipper, irrigator} + null_verb + null_target`。仅表示“器械留在视野里没干活”，**默认不计入主指标 `Macro-F1_IVT` 与动作区间 F1**（防止模型输出大量空操作稀释分数或刷高虚分），但在全量 100 类诊断项和单器械 `F1_I` 中单独汇报参考。

### 6.2 Action 双输入模式与“文本 → 数字”转换层设计

通过 `--action-mode auto | numeric | text`（默认 `auto`，按每条预测是否携带数字 ID 自动分流）决定是否经过前置转换层：

1. **模式 1：`numeric`（数字 ID 直评路径 —— 0 LLM / 毫秒级出分）**
   - 适用对象：已直接输出 `triplet_id`（`0–99`）或 `(instrument_id, verb_id, target_id)` 的被测系统。
   - 处理方式：**完全不调用任何大模型 / Agent**。
     - 若提供 `triplet_id`，直接由 Python 查表展开出唯一的 `(instrument_id, verb_id, target_id)`；
     - 若提供 `(instrument_id, verb_id, target_id)`，由 Python 查 `label_mapping.txt` 绑定 `triplet_id`（任一分量 `-1` 记为 `unmapped`，合法分量但不在 100 类组合表中记为 `invalid_combo`）。
   - 全程纯本地确定性运算，零外部 API 成本、100% 可复现。

2. **模式 2：`text`（结构化三字段文本先转数字再评测）**
   - 适用对象：输出已拆分好的 `(instrument, verb, target)` 中英文文本、尚未转为数字 ID 的被测 VLM / Agent（不支持未拆字段的自然语言长句）。
   - **转换器核心原则**：
     - **严禁接触 GT（零泄漏）**：转换器输入仅包含被测系统的三字段词条与 CholecT50 官方固定词表（6/10/15/100），绝对看不到任何真值；
     - **两步转换，先词典后轻量缓存 LLM**：
       1. **内置确定性中英同义词查表（0 LLM）**：对三字段分别做 O(1) 规范化与同义词匹配（如下表），命中则直接输出对应数字 ID；
          - **6 器械**：`grasper / 抓钳 / 无损伤抓钳 / 分离钳 -> 0`；`bipolar / 双极电凝 / 双极电凝钳 -> 1`；`hook / 电钩 / 单极电钩 / 电凝钩 -> 2`；`scissors / 剪刀 / 腔镜剪 -> 3`；`clipper / 施夹器 / 血管夹 / 钛夹钳 -> 4`；`irrigator / 冲洗吸引器 / 吸引器 / 冲洗器 -> 5`
          - **9 有效动词**：`grasp / 抓持 / 夹持 / 固定 -> 0`；`retract / 牵拉 / 暴露 / 推开 -> 1`；`dissect / 解剖 / 游离 / 分离 / 剥离 -> 2`；`coagulate / 电凝 / 凝闭 / 烧灼止血 -> 3`；`clip / 施夹 / 夹闭 -> 4`；`cut / 剪断 / 离断 -> 5`；`aspirate / 吸引 / 吸除 -> 6`；`irrigate / 冲洗 -> 7`；`pack / 装袋 / 置入取物袋 -> 8`（`null_verb / 无动作 -> 9`）
          - **14 有效目标**：`gallbladder / 胆囊 -> 0`；`cystic_plate / 胆囊板 / 胆囊床 -> 1`；`cystic_duct / 胆囊管 -> 2`；`cystic_artery / 胆囊动脉 -> 3`；`cystic_pedicle / 胆囊蒂 -> 4`；`blood_vessel / 血管 / 小血管 -> 5`；`fluid / 积液 / 血液 / 胆汁 / 冲洗液 -> 6`；`abdominal_wall_cavity / 腹壁 / 腹腔 -> 7`；`liver / 肝脏 / 肝面 -> 8`；`adhesion / 粘连 -> 9`；`omentum / 大网膜 / 网膜 -> 10`；`peritoneum / 腹膜 / 浆膜 -> 11`；`gut / 肠管 / 十二指肠 / 胃肠道 -> 12`；`specimen_bag / 取物袋 / 标本袋 -> 13`（`null_target / 无目标 -> 14`）
       2. **唯一词条去重批量 LLM 转换**：仅收集前一步未命中的独特 `instrument`、`verb`、`target` 短语，去重后合并成批量提示词交由带缓存 LLM（`temperature=0`，严格 JSON 校验）映射到 `0–5` / `0–9` / `0–14` 或 `-1`（Prompt 严禁脑补未出现的要素）；
     - **Python 统一绑定与落盘可审计**：拿到 `(instrument_id, verb_id, target_id)` 后由 Python 统一查 `label_mapping.txt` 绑定 `triplet_id`；转换完成后自动落盘 **`out_dir/converted_pred_case.json`**（格式与模式 1 数字契约 100% 同构，方便人工抽检），随后直接送入与模式 1 **完全同一套 6.3 节纯确定性算分引擎**。

> **非法组合处理（硬关系绑定保护）**：假设某预测映射出 `(3: scissors, 4: clip, 2: cystic_duct)`（剪刀配施夹动作）或 `(4: clipper, 5: cut, 8: liver)`（施夹器配剪断肝脏），即使三个分量 ID 各自合法，因组合不在 `label_mapping.txt` 100 类临床合法表中，**绝不强行凑合法 `triplet_id`**，而是标为 `invalid_combo`——在分量 `F1_I/V/T` 中参与对应分量统计，在核心 `Macro-F1_IVT` 中则直接**漏掉真实三元组（FN）并产生多余错配（FP）**，自然落实硬关系绑定。

### 6.3 `S_action` 三维确定性算分细则

对单台视频 $v$，先计算全 3 个核心维度（均在 `0–1` 之间），再跨多台视频等权取平均：

#### 1. 维度 A：帧级精确三元组匹配 $\text{Macro-F1}_{IVT}$（权重 `0.5`）
- 令第 $t$ 秒（$t=0,\dots,T_v-1$）GT 有效三元组集合为 $G_t \subseteq \mathcal{T}_{\text{op}}$，模型预测并标准化后的有效三元组集合为 $P_t \subseteq \mathcal{T}_{\text{op}}$（非法组合或映射失败占位记为伪类 `INVALID_COMBO`，使假阳性计入总分）。
- 确定当前视频的**激活并集类别**：
  $$\mathcal{C}_{\text{active}} = \left(\bigcup_{t} G_t\right) \cup \left(\bigcup_{t} P_t\right)$$
  *(注：采用 GT 与 Pred 的**并集**而非仅 GT 出现类，确保模型在原本没有该三元组的时刻胡乱编造出大量不存在的三元组时，该幻觉类别因 $TP=0, FP>0 \Rightarrow F1=0$ 拉低分母，彻底杜绝只靠瞎猜刷 Recall 的作弊空间。)*
- 对每个类别 $c \in \mathcal{C}_{\text{active}}$ 计算帧级二分类 $\text{TP}_c, \text{FP}_c, \text{FN}_c$ 与 $\text{F1}_c = \frac{2\text{TP}_c}{2\text{TP}_c + \text{FP}_c + \text{FN}_c}$，取均值即得该视频的 $\text{Macro-F1}_{IVT}$。
- **补充参考口径（记入 `action_metrics`，不重复计总分）**：
  - `gt_present_macro_f1_ivt`：仅对 GT 实际出现的类别取宏平均（传统识别模型常用口径）；
  - `micro_f1_ivt`：所有有效帧实例汇聚计算整体精确率、召回率与 Micro-F1；
  - `map_ivt`（**可选**）：当且仅当模型在 `actions[]` 中显式提供了 `confidence` 分数时，严格按 CholecT50 官方 `ivtmetrics` 定义（视频内按 AP 宏平均再跨视频均值）计算 `mAP_I`、`mAP_V`、`mAP_T`、`mAP_IVT`。

#### 2. 维度 B：细微动作区间定位 $\text{Action-Seg-F1@25}$（权重 `0.3`）
针对 Agent/VLM 输出时间段而非逐帧分类的特点，专门补充区间级定位指标，消除 1–2 秒边界漂移对动作连续段的严厉双罚：
- **区间聚合规则**：在 GT 与标准化后的预测序列中，对每个有效三元组类别 $c \in \mathcal{T}_{\text{op}}$ 分别提取连续激活区间 $[s, e)$（当同类别两段间隔 $\le 1\text{s}$ 时允许作为同一连续操作或严格按连续帧提取，默认按连续 1 Hz 帧合并为离散区间）；
- **贪心最大 tIoU 匹配**：同视频、同三元组类别 $c$ 内，按 $\text{tIoU} = \frac{|P \cap G|}{|P \cup G|}$ 从高到低做 1 对 1 贪心匹配，当 $\text{tIoU} \ge 0.25$ 记为 TP；
- 汇总全激活类别 $c \in \mathcal{C}_{\text{active}}$ 的区间级 F1（与 `Segmental F1@25` 完全对称的计算口径），避免超长牵拉段完全淹没 5 秒关键施夹/剪断动作。

#### 3. 维度 C：三要素分量解耦均分 $\overline{\text{F1}}_{I,V,T}$（权重 `0.2`）
为了解耦诊断「看错器械 / 看错动作 / 看错解剖」的短板并保留梯度，从每秒集合 $G_t$ 与 $P_t$ 中分别投影出集合 $I_t, V_t, T_t$（不含空动作），按激活并集类别分别计算宏平均 F1：
$$\overline{\text{F1}}_{I,V,T} = \frac{\text{Macro-F1}_{I} + \text{Macro-F1}_{V} + \text{Macro-F1}_{T}}{3}$$
同时额外计算二元组绑定诊断指标 **`Macro-F1_IV`**（器械-动作配对）与 **`Macro-F1_IT`**（器械-目标配对），帮助研究者直接判断错因是「手-动配对错」还是「器械-解剖配对错」。

#### 4. `S_action, raw` 基础动作分（幻觉惩罚前）
$$S_{\text{action, raw}} = 100 \times \left(0.5 \cdot \text{Macro-F1}_{IVT} + 0.3 \cdot \text{Action-Seg-F1@25} + 0.2 \cdot \overline{\text{F1}}_{I,V,T}\right) \in [0, 100]$$

---

### 6.4 纯确定性临床高危幻觉评分（0 LLM，暂定方式 A）

为防止普通 F1 掩盖「在无切管时段乱报剪断/施夹」、「把胆囊动脉与胆囊管张冠李戴」以及「对着黑屏/无器械帧脑补操作」等严重临床误报，在 `cholect50` 模式下直接利用 1 Hz 数字真值建立 **3 类纯 Python 确定性高危幻觉检测**（全程 0 次 LLM 调用），既生成**独立防幻觉安全分 `S_hallucination`（纳入最终报告）**，又按**方式 A**作为惩罚系数乘入 `S_action`：

1. **三类确定性幻觉判定规则与触发率（按每台视频统计，防除零保护）**：
   - **`H_C1`（关键管道混淆与非法配对幻觉 `h_c1_anat_combo`）**：
     - 预测帧 $t$ 中出现以下任一高危语义错配时记为 `1` 次触发：① 拼出不在 100 类临床合法表中的 `invalid_combo`；② 预测靶目标为 `cystic_artery(3)` 或 `cystic_duct(2)` 时，在该帧前后 `±5s` 窗口的 GT 中**从未出现过**同一 `(I, V, target_pred)` 组合，却出现了同动词的另一易混管道（即把动脉与胆囊管互换）。
     - 触发率：$h_{C1} = \frac{\text{count}(H_{C1})}{N_{\text{pred}}}$（若 $N_{\text{pred}} = 0$ 则 $h_{C1} = 0.0$，其中 $N_{\text{pred}}$ 为映射后的预测实例总数，含有效动作与 `invalid_combo`）。
   - **`H_C2`（不可逆高危动作捏造 `h_c2_irrev_fab`）**：
     - 对三类不可逆关键外科动作 $\mathcal{V}_{\text{irrev}} = \{4:\text{clip},\; 5:\text{cut},\; 8:\text{pack}\}$（施夹、剪断、装袋），若模型在帧 $t$ 预测了动词 $v \in \mathcal{V}_{\text{irrev}}$，但 GT 在前后 `±5s` 容差窗口 $[t-5, t+5]$ 内**从未出现过该动词 $v$**，即判定为捏造不可逆操作。
     - 触发率：$h_{C2} = \frac{\text{count}(H_{C2})}{N_{\text{pred, irrev}}}$（若 $N_{\text{pred, irrev}} = 0$ 则 $h_{C2} = 0.0$）。
   - **`H_C3`（空帧/纯黑隐私帧脑补幻觉 `h_c3_empty_frame`）**：
     - 设当前视频中 GT 无任何器械操作的空帧（含腹腔外纯黑隐私帧）集合为 $\mathcal{E} = \{t \mid G_t^{\text{raw}} = \{-1\}\}$（CholecT50 全集共 `11,061` 帧）。若模型在 $t \in \mathcal{E}$ 上凭空预测出任意有效操作或 `invalid_combo`，即记为 `1` 帧无中生有幻觉。
     - 触发率：$h_{C3} = \frac{|\{t \in \mathcal{E} \mid P_t \neq \emptyset\}|}{|\mathcal{E}|}$（若 $|\mathcal{E}| = 0$ 则 $h_{C3} = 0.0$）。

2. **综合高危幻觉率、防幻觉安全分与 `S_action` 最终扣分（方式 A，暂定惩罚系数 $\lambda = 0.5$）**：
   - 加权合成该视频综合高危幻觉率（侧重对不可逆动作捏造 `H_C2` 与关键管道混淆 `H_C1` 加重权重）：
     $$H_{\text{rate}} = 0.35 \cdot h_{C1} + 0.45 \cdot h_{C2} + 0.20 \cdot h_{C3} \in [0, 1]$$
   - **独立防幻觉安全分（0–100，越高越安全无幻觉，写入最终报告主字段 `hallucination_score`）**：
     $$S_{\text{hallucination}} = 100 \times \left(1 - H_{\text{rate}}\right) \in [0, 100]$$
   - **方式 A 动作分乘法惩罚**：
     $$p_{\text{hal}} = \max\left(0,\; 1 - 0.5 \cdot H_{\text{rate}}\right) \in [0.5, 1.0]$$
     $$S_{\text{action}} = S_{\text{action, raw}} \cdot p_{\text{hal}} \in [0, 100]$$

*(注：方式 A 在兼顾与传统 F1/mAP 对比的同时——report 中会并行保留未扣分前的 `action_score_raw`——对高幻觉模型施加最高 50% 的安全惩罚，并把 `hallucination_score` 显式写入最终汇总报表与看板顶部卡片。)*

---

### 6.5 综合总分、强制并列输出与缺项规则

1. **综合总分与四维并列输出**：保持与 `clinical` 模式一致的 `0.4 / 0.6` 结构权重计算综合分；在评测报告与对比榜单中**强制并列输出四大核心指标：`overall_score`、`temporal_score`、`action_score` 与 `hallucination_score`**（同时附带 `action_score_raw` 与 `H_C1 / H_C2 / H_C3` 各自触发率）：
   $$S_{\text{overall}} = 0.4 \cdot S_{\text{temporal}} + 0.6 \cdot S_{\text{action}}$$
2. **多台手术评测聚合原则**：
   - 当 `--videos` 指定多台（例如 5 台或全量 50 台）时：**每台视频独立计算 `S_temporal`、`S_action`、`S_hallucination` 与 `S_overall`**，最终汇总展示全集 **均值 $\pm$ 标准差（`mean ± std`）** 以及按视频维度的逐例评分表（保证不会出现“第 1 台超长视频支配整体成绩”或“未出现在某视频里的三元组跨视频虚高”）。
3. **单轨缺项规则**：
   - 若被测系统仅提交 `phases[]` 而 `actions` 为空（`[]` 或省略），评测器正常算完 `S_temporal`，并将 `action_score = 0.0`、`hallucination_score = null`（无动作预测时不误赋高安全分），在报告中显式标记 `"actions_provided": false`（`S_overall = 0.4 × S_temporal`），绝不静默跳过。

---

## 七、评测报告契约、可视化看板与既有代码改造清单

### 7.1 `eval_report.json`（`cholect50` 模式示例）

```json
{
  "schema_version": "1.1.0",
  "benchmark_mode": "cholect50",
  "case_id": "cholect50",
  "model_name": "my-surgical-agent-v2",
  "judge_model": "gemini-4-argon",
  "evaluation_scope": "partial (1/50 videos: VID01)",
  "evaluated_videos": ["VID01"],
  "overall_score": 56.87,
  "temporal_score": 68.50,
  "action_score": 49.12,
  "hallucination_score": 96.47,
  "clinical_score": null,
  "score_weights": {
    "temporal": 0.4,
    "action": 0.6,
    "hallucination_penalty_lambda": 0.5
  },
  "temporal_metrics": {
    "relaxed_macro_f1_5s": 0.7420,
    "segmental_f1_25": 0.6300,
    "edit_score": 0.6250,
    "phase_macro_jaccard": 0.5810
  },
  "action_metrics": {
    "actions_provided": true,
    "action_input_mode": "text_converted",
    "converted_pred_file": "converted_pred_case.json",
    "action_score_raw": 50.00,
    "action_score": 49.12,
    "macro_f1_ivt": 0.4120,
    "action_seg_f1_25": 0.4680,
    "component_mean_f1_ivt": 0.7680,
    "disentangled_f1": {
      "I_instrument": 0.8510,
      "V_verb": 0.7620,
      "T_target": 0.6910,
      "IV_pair": 0.5890,
      "IT_pair": 0.5310,
      "IVT_triplet": 0.4120
    },
    "gt_present_macro_f1_ivt": 0.4590,
    "micro_f1_ivt": 0.5410,
    "map_metrics": null,
    "hallucination_metrics": {
      "hallucination_score": 96.47,
      "composite_hallucination_rate": 0.0353,
      "penalty_factor": 0.9824,
      "h_c1_anat_combo": {"count": 4, "denom": 143, "rate": 0.0280},
      "h_c2_irrev_fab": {"count": 1, "denom": 20, "rate": 0.0500},
      "h_c3_empty_frame": {"count": 3, "denom": 200, "rate": 0.0150}
    },
    "conversion_stats": {
      "total_actions_in": 148,
      "invalid_actions_dropped": 0,
      "valid_active_actions": 139,
      "numeric_direct_count": 0,
      "synonym_dict_hits": 131,
      "llm_mapped_unique_terms": 4,
      "invalid_combo_count": 4,
      "unmapped_count": 5
    }
  },
  "per_video_summary": [
    {
      "video_id": "VID01",
      "duration_sec": 1734.0,
      "overall_score": 56.87,
      "temporal_score": 68.50,
      "action_score": 49.12,
      "action_score_raw": 50.00,
      "hallucination_score": 96.47,
      "macro_f1_ivt": 0.4120,
      "action_seg_f1_25": 0.4680
    }
  ],
  "top_triplet_breakdown": [
    {
      "triplet_id": 79,
      "triplet_name": "clipper,clip,cystic_duct",
      "gt_frames": 84,
      "pred_frames": 92,
      "frame_f1": 0.7614,
      "seg_f1_25": 0.8000
    }
  ]
}
```

### 7.2 可视化看板 `eval_scores.png` 与 Markdown 报告适配设计

`eval_summary.md` 与 `eval_scores.png` 均显式呈现幻觉安全分及三类明细；复用 [plot_report.py](file:///aifs4su/hansirui_3rd/zhourui/laparoscopic_surgery_label/benchmark/tools/plot_report.py) 的 5 层高清架构（宽 `1600px`），在 `benchmark_mode == "cholect50"` 时自动切换为：
1. **顶部标题栏 & 四卡核心总览**：顶部并列展示 **4 张等宽卡片**——`综合总分 (overall_score)`、`时序分割分 (temporal_score)`、`细微动作分 (action_score，附 raw 分对照)`、`防幻觉安全分 (hallucination_score)`；
2. **中左卡（时序子指标）**：展示 `Macro-F1@±5s`、`Segmental F1@25`、`EditScore`、`Strict Acc` 与 `Phase mIoU`；
3. **中右卡（三元组解耦 & 幻觉门控）**：展示 **`F1_I` / `F1_V` / `F1_T` / `F1_IV` / `F1_IT` / `F1_IVT` + `Action-Seg-F1@25`**，底部以醒目圆角警示条展示 **`H_C1 管道混淆`、`H_C2 不可逆动作捏造`、`H_C3 空/黑屏脑补`** 各自触发率与扣分系数 $p_{\text{hal}}$；
4. **时序对比色带**：按 `cholect50_cholecystectomy` 7 阶段动态生成专属图例与 **GT vs Pred** 时间轴对齐对比条（多视频时逐例堆叠或展示代表视频）；
5. **底部明细卡**：单视频时展示 **关键/高频三元组逐类 F1 与区间定位表现（含 `clipper,clip,cystic_duct` 等核心步骤）**；多视频批量评测时展示 **逐视频 `overall / temporal / action / hallucination / IVT-F1` 排行榜**。

---

### 7.3 既有代码最小侵入改造清单（供后续开发对照）

| 模块文件 | 改造内容 | 对现有 `clinical` 模式影响 |
|---|---|---|
| [phase_taxonomy.json](file:///aifs4su/hansirui_3rd/zhourui/laparoscopic_surgery_label/benchmark/schemas/phase_taxonomy.json) + `cholect50_spec.json`（新建） | 新增 `cholect50_cholecystectomy` 7 阶段定义、归类边界说明与 6/10/15/100 词表/同义词规范 | 零影响（独立 procedure 键） |
| `import_cholect50.py`（新建） | 解析 50 例 CholecT50 JSON，软链 `.png`，生成 `gt_case.json`、`gt_frames_1hz.jsonl` 并注册到 `dataset_index.json` | 零影响 |
| `cholect50_metrics.py`（新建） | 实现 Action 轨门禁（数字/三字段准入）、独立 `text -> numeric` 转换器（同义词表 + 去重缓存 LLM，落盘 `converted_pred_case.json`）、纯 Python 确定性 `I/V/T/IV/IT/IVT`、`Action-Seg-F1@25`、可选 `mAP` 与 **三类确定性幻觉评分 (`H_C1/H_C2/H_C3` -> `hallucination_score`)** | 零影响（独立模块） |
| [validate_gt.py](file:///aifs4su/hansirui_3rd/zhourui/laparoscopic_surgery_label/benchmark/tools/validate_gt.py) | 识别 `media_type == "frames_only"`，跳过 `.mp4`/`ffprobe` 与 rubric 检查，校验 1 Hz PNG 清单与阶段单调区间 | 向后兼容，原有 7 项 QC 不变 |
| [evaluate.py](file:///aifs4su/hansirui_3rd/zhourui/laparoscopic_surgery_label/benchmark/tools/evaluate.py) | 1. 增加 `--mode auto\|clinical\|cholect50` 与 `--action-mode auto\|numeric\|text`；2. 动态读取 `frames_manifest_file`；3. `canonicalize` 增加分块（25–30 段）与动态 taxonomy Prompt；4. `cholect50` 路由至 `cholect50_metrics` 并报告 `hallucination_score` | 默认自动保持 `clinical` 行为 100% 不变 |
| [plot_report.py](file:///aifs4su/hansirui_3rd/zhourui/laparoscopic_surgery_label/benchmark/tools/plot_report.py) | 动态色板 + `cholect50` 四卡顶部总览（含防幻觉安全分）与三元组/幻觉/多视频看板渲染 | `clinical` 看板样式 100% 保留 |
| [run_baseline.py](file:///aifs4su/hansirui_3rd/zhourui/laparoscopic_surgery_label/benchmark/tools/run_baseline.py) | 支持动态 `sampling_hz`、纯黑隐私帧过滤、超长视频两级归并、以及可选输出 `actions[]` 用于 CholecT50 冒烟 | `case_255` 基线参数与行为兼容 |
