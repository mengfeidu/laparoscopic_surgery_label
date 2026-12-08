# 腹腔镜手术视频标注 Benchmark 设计文档

本文档定义腹腔镜手术视频标注 Benchmark 的真值（Ground Truth, GT）组织规范、多维打分体系、输入输出协议与质控流程。所有评测均以 `benchmark/human_gt_raw/` 中由临床外科专家完成的人类标注数据作为打分真值基准。

> [!TIP]
> - 若你正在接入被测标注系统或手动启动评测，请直接参阅面向使用者的实操手册：[benchmark/USAGE.md](./USAGE.md)（含环境配置、命令行用法、输入/输出数据契约与报告排查）。
> - 若需查阅 **CholecT50 模式**（Phase 与细微 `<I, V, T>` 动作双轨解耦评测）的架构设计与评分细则，请参阅：[benchmark/CHOLECT50_DESIGN.md](./CHOLECT50_DESIGN.md)。

---

## 整体架构概览

整套 Benchmark 采用**「离线真值构建与质控 → 被测系统黑盒推理 → 自动化双模块评测」**三层解耦设计：

### 图 1：Benchmark 三层解耦架构与真值隔离边界

```mermaid
flowchart TD
    subgraph L1["第一层：离线真值构建与质控层 (Offline GT Layer)"]
        RAW["human_gt_raw (只读: 源视频 MP4 + 专家 Excel)"]
        SCHEMA["schemas/phase_taxonomy.json (标准阶段体系 P1-P8)"]
        RUBRIC_SRC["rubrics/*.rubric.json (人工锁定四槽位细则)"]
        BUILD["format_gt.py + build_rubric.py + validate_gt.py (7项硬性QC)"]
        PUB_VIEW["公开测试视图: videos/*.mp4 + frames_5hz/*.jpg + 脱敏时间戳与术式名先验"]
        GT_VAULT["隔离真值库 (严禁被测系统读取): gt_case.json + gt_eval_rubric.json + 逐帧阶段真值"]

        RAW --> BUILD
        SCHEMA --> BUILD
        RUBRIC_SRC --> BUILD
        BUILD --> PUB_VIEW
        BUILD --> GT_VAULT
    end

    subgraph L2["第二层：被测标注系统层 (System Under Test - 黑盒解耦)"]
        EXT["可选外部知识 (医学教材 / 手术指南 / 私有词表)"]
        SUT["任意被测 VLM / Agent 流水线 (如 run_baseline.py)"]
        PRED["pred_case.json (自由中文阶段名 + 操作描述 + 起止秒数, 无词表约束)"]

        PUB_VIEW --> SUT
        EXT --> SUT
        SUT --> PRED
    end

    subgraph L3["第三层：自动化双模块评测层 (Benchmark Evaluator - evaluate.py)"]
        GATE["Validity Gate (合法性清洗 + 重叠裁剪)"]
        MAP["评测器内部阶段归类 (自由中文映射至 P1-P8)"]
        T_CALC["Python 确定性时序计算"]
        T_SCORE["时序分割分 S_temporal"]

        ALIGN["时间交集聚合与覆盖率 c_k"]
        JUDGE["Judge API 离散核查 (temp=0, 关系绑定槽位 + 自洽 α_k + H1-H3)"]
        C_CALC["Python 精确算术汇总"]
        C_SCORE["临床内容分 S_clinical"]

        OUT["并列输出 S_overall + S_temporal + S_clinical -> eval_report.json + eval_summary.md + eval_scores.png"]

        PRED --> GATE
        GATE --> MAP
        SCHEMA --> MAP
        MAP --> T_CALC
        GT_VAULT --> T_CALC
        T_CALC --> T_SCORE

        GATE --> ALIGN
        GT_VAULT --> ALIGN
        ALIGN --> JUDGE
        GT_VAULT --> JUDGE
        JUDGE --> C_CALC
        C_CALC --> C_SCORE

        T_SCORE --> OUT
        C_SCORE --> OUT
    end
```

### 图 2：单病例双模块算分数据流

```mermaid
flowchart LR
    PRED_IN["pred_case.json (经 Validity Gate 清洗)"]
    T1["5 Hz 有效帧投影 (跳过尾部未标帧, 空缺记 UNLABELED)"]
    T2["Macro-F1@±5s (0.5) + Segmental F1@25 (0.3) + EditScore (0.2)"]
    TS["S_temporal (权重 0.4)"]

    C1["按 GT 阶段聚合重叠预测并计算覆盖率 c_k"]
    C2["关系绑定四槽位均值 R_k (S1意图 / S2解剖 / S3器械 / S4动作)"]
    C2B["阶段语义自洽系数 α_k ∈ {1.0, 0.5, 0.0}"]
    C3["三类幻觉扣分 max(0, 1 - 0.3 * H_k)"]
    CS["全阶段等权均值 S_clinical (权重 0.6)"]

    FINAL["综合总分 S_overall = 0.4 * S_temporal + 0.6 * S_clinical"]

    PRED_IN --> T1 --> T2 --> TS --> FINAL
    PRED_IN --> C1 --> C2 --> C2B --> C3 --> CS --> FINAL
```

### 核心组件职责速查

| 组件 / 目录 | 所属层 | 核心职责 |
|---|---|---|
| `format_gt.py` / `build_rubric.py` / `validate_gt.py` | 离线 GT 构建与质控 | 解析专家 Excel、生成视频 PTS 时间轴、抽取 5 Hz 原分辨率纯图、同步锁定 Rubric 并执行 7 项 QC |
| `run_baseline.py` | 被测系统示例 | 严格隔离真值库，仅读取脱敏帧图与术式名先验，演示两步法（32s 窗口观察 → 视频级合并）生成 `pred_case.json` |
| `api_client.py` | 公共接口层 | 从环境变量安全加载 API Key 并脱敏，支持线程安全并发、退避重试与网关 JSON 格式修复 |
| `evaluate.py` | 自动评测引擎 | Validity Gate 清洗、自由文本阶段归类、确定性时序计算、Judge 离散核查与报表生成 |

---

## 1. 专家真值（GT）数据格式化方案

### 1.1 设计原则与存储策略

1. **完全对齐人类专家标注粒度**
   - 现阶段 GT 严格忠实于人类临床专家的原始标注粒度，即：**手术阶段区间（`phases`）+ 关键事件时间点（`key_events`）+ 临床备注（`note_zh`）**，暂不引入细粒度原子器械–动作–目标三元组词表。
2. **原始数据与评分标尺两层解耦**
   - **原始数据严格只读**：`benchmark/human_gt_raw/` 作为原始专家标注 Excel 与源视频归档目录，保持**绝对只读**，任何脚本不得修改其中内容。
   - **事实真值与评分标尺分离**：`gt_formatted/<case_id>/gt_case.json` 保持 100% 纯净的医生原始文字记录与帧时间对齐；离线人工审核锁定的宏观阶段映射与四槽位临床评分细则（`gt_eval_rubric.json`）独立存放。
   - **Git 资产保护**：由于 `gt_formatted/` 含大规模视频与抽帧图片已被 `.gitignore` 忽略，标准阶段词表（`benchmark/schemas/phase_taxonomy.json`）与锁定评分细则源文件（`benchmark/rubrics/<case_id>.rubric.json`）保存在受 Git 追踪的目录中，再由格式化与同步工具校验并同步生成 `gt_formatted/<case_id>/gt_eval_rubric.json`。
3. **原视频与 5 Hz 原始分辨率抽帧双存**
   - **`videos/`（直接存放原视频）**：将 `human_gt_raw/<case_id>/video/` 中的全部源 `.mp4` 文件完整复制至格式化目录并做 `SHA256` 校验。原视频作为整套 Benchmark 的唯一时间基准，使 `gt_formatted/` 完全自包含，既可直接评测原生视频流输入模型，也保留未来扩展其他采样率的能力。
   - **`frames_5hz/`（预抽 5 Hz 原始分辨率纯净图片集）**：按统一时间网格预先抽取 5 Hz JPEG 图片，**保持源视频原始分辨率（如 `1920×1080`）**，高质量保存。
     - **画面保持纯净**：不在图像内部或顶部/底部焊接时间戳文字条、帧号黑边或拼图边框，避免干扰不同视觉编码器或不同提示策略（逐帧、2×2、4×4 拼图等）的公平对比。帧号与时间戳通过外部清单 JSON 绑定。
     - **消除变帧率解码漂移**：对于变帧率（VFR）手术视频，统一预抽并锁定官方唯一一套 5 Hz 采样帧，可确保所有被测模型看到的图像序列 100% 一致，同时避免每次评测重复解码海量视频帧。
     - **分片子目录组织**：按视频分片建子目录（如 `frames_5hz/VID001/000000.jpg`），避免单目录堆放数万个文件影响分布式文件系统检索性能。
4. **三套坐标预对齐**
   - 每条阶段区间与关键事件同时绑定三套时间/位置坐标：**秒数**（分片内局部秒数 `local_time` + 全病例拼接全局秒数 `global_time`）、**源视频 0-based 显示顺序帧号**（`source_frames`）与 **5 Hz 采样帧序号**（`frames_5hz`），便于评测脚本无缝对接不同输出形式的模型。

---

### 1.2 原始数据特性与清洗规则（基于 `case_255` 实测）

通过对首例专家真值 `benchmark/human_gt_raw/case_255` 的结构化检查，确定以下 6 项强制清洗与对齐规则：

1. **多段分片与变帧率（VFR）视频处理**
   - 单台完整手术通常被录制成多段连续的 MP4 文件（例如 `case_255` 包含 `2023-06-12_233858_VID001.mp4` 至 `VID007.mp4` 共 7 段，`1920×1080`，总时长 `4302.83` 秒 / 约 `71.7` 分钟，总可解码源帧数 `97,811` 帧，变帧率均值约 `22.73 fps`，`time_base=1/6000`）。
   - 医生在 Excel 中对**每段视频独立从 `00:00:00` 开始计时**，且相邻视频间存在语义延续（如 `VID001` 末尾的止血延续至 `VID002` 开头；`VID004`–`VID006` 连续进行顺行胆囊切除）。格式化时需同时保留分片内坐标（`local_time`）和按 `VID001..VID00K` 累加的全病例连续坐标（`global_time`）。
2. **Excel 分块直读（严禁依赖 `提交表（自动）`）**
   - 原始标注表（如 `病例255-腹腔镜胆囊切除术标注.xlsx`）包含 `手术阶段`、`关键事件`、`提交表（自动）`、`整理计算`（隐藏）4 个 Sheet。
   - 实测发现医生未填写 `手术阶段` 中的「视频 N · 文件名」单元格，导致依赖公式的 `提交表（自动）` 中「视频文件名」列全为空。
   - 因此，转换程序**严禁直接读取 `提交表（自动）`**，必须按模板分块结构直接解析 `手术阶段`（每段视频预留 20 行）与 `关键事件`（每段视频预留 40 行），按 `视频 1..K` 顺序与按文件名排序的 `VID001..VID00K` 文件自动绑定，并反向校验区间终点不超过对应视频时长。
3. **Excel 时间格式解析与浮点归整**
   - Excel 内部通常将 `HH:MM:SS` 存为占 `86400` 秒的比例浮点数（如 `0.00399305555555556 × 86400 = 345.0s`，即 `00:05:45`）。解析时需乘以 `86400` 并做整秒/毫秒精度归整，消除二进制浮点误差；同时兼容文本型时间字符串（如 `"00:05:45"`）。
4. **源帧 PTS 映射与 5 Hz 网格抽帧规则**
   - 使用 `tools/bin/ffprobe` 读取每段源视频所有可解码视频帧的真实显示时间戳（`best_effort_timestamp_time` / `pts_time`），减去首帧 PTS 归零，**严禁使用 `coded_picture_number` 代替显示顺序帧号**（实测部分 MP4 容器中存在 1–2 个无法解码出画面的冗余数据包，必须以实际可解码帧序列为准）。
   - 5 Hz 采样按全片 `k × 0.2s`（`k = 0, 1, 2, ...`）网格，选取每个网格点之后首个真实 PTS 不早于 `k × 0.2s` 的源视频帧（不重复抽取同一源帧，不通过复制图像伪造恒定帧率）。
   - 使用 `tools/bin/ffmpeg` 按源视频帧号 `n`（平衡二叉树 `select` 滤镜）导出原始分辨率纯净 JPEG，确保图片内容与源帧号、真实 PTS 一一对应。
5. **末尾 `<1s` 整秒截断保护（`unannotated_tail`）**
   - 人类专家标注时间精确到整秒（如 `case_255` 的 `VID001` 实长为 `648.584s`，末段标至 `00:10:48` 即 `648.0s`；`VID007` 实长为 `408.569s`，末段标至 `00:06:48` 即 `408.0s`），每段末尾存在少量未标注尾帧。
   - 这些尾帧必须在 `gt_case.json` 中显式记入 `unannotated_tail`，并在 `gt_frames_5hz.jsonl` 中标记 `"is_annotated": false`（`phase_id: null`）。评测脚本在算分时自动跳过未标注尾帧，避免边界误差或假阳性误判。
6. **`关键事件` 页兼容处理**
   - 解析 `关键事件` Sheet 的下拉枚举事件（`出血`、`止血`、`夹闭/切断`、`取标本`、`镜头拔出体外`）、发生时间及备注，绑定到分片/全局时间与最近邻 5 Hz 采样帧。
   - 若某病例未单独填写 `关键事件` 页（如 `case_255`），`key_events` 字段保留空数组 `[]`，不得强行从阶段备注中猜测拆出未标定时刻的点事件。

---

### 1.3 目录组织结构

```text
benchmark/
├── README.md                            # 本 Benchmark 设计文档
├── USAGE.md                             # Benchmark 使用手册（使用方式、被测系统数据格式与测评方法）
├── CHOLECT50_DESIGN.md                  # CholecT50 模式架构与评分细则设计文档（Phase + 三元组 Action 双轨评测）
├── schemas/                             # [Git 追踪] 标准化词表与结构规范
│   └── phase_taxonomy.json              # 标准手术阶段大类体系（含 UNLABELED 保留码）
├── rubrics/                             # [Git 追踪] 离线锁定的人工核查评分细则源文件
│   └── case_255.rubric.json             # case_255 全 25 阶段四槽位细则与幻觉红线（locked=true）
├── human_gt_raw/                        # [只读] 原始专家标注 Excel 与源视频
│   └── case_255/
│       ├── human_label/
│       │   └── 病例255-腹腔镜胆囊切除术标注.xlsx
│       └── video/
│           ├── 2023-06-12_233858_VID001.mp4
│           └── ... (VID001 ~ VID007)
├── gt_formatted/                        # [格式化标准真值]
│   ├── dataset_index.json               # 全量 Benchmark 病例索引与数据指纹汇总
│   └── case_255/
│       ├── videos/                      # 完整原视频文件（带 SHA256 校验）
│       │   ├── 2023-06-12_233858_VID001.mp4
│       │   └── ... (VID001 ~ VID007)
│       ├── frames_5hz/                  # 预抽 5 Hz 原始分辨率纯净图片集
│       │   ├── VID001/
│       │   │   ├── 000000.jpg
│       │   │   └── ...
│       │   └── ... (VID001 ~ VID007)
│       ├── timelines/                   # 每段视频的逐帧 PTS 映射
│       │   ├── VID001.timeline.json
│       │   └── ... (VID001 ~ VID007)
│       ├── gt_case.json                 # 【核心真值】分片元数据 + 阶段区间 + 关键事件
│       ├── gt_eval_rubric.json          # 【评分标尺】同步自 benchmark/rubrics/ 的锁定评分细则
│       ├── gt_frames_5hz.jsonl          # 【逐帧清单】5 Hz 每张图的坐标与阶段标签
│       └── gt_summary.csv               # 【人工核对表】扁平 CSV，便于 Excel/Pandas 抽检
├── tools/                               # [Git 追踪] 构建、评测与基线脚本
│   ├── format_gt.py                     # 转换脚本：解析 Excel + ffprobe 对齐 + 拷贝视频 + 抽 5Hz 图
│   ├── build_rubric.py                  # Rubric 管理：初始化草稿 / 校验并同步锁定细则至 gt_formatted
│   ├── validate_gt.py                   # 质控脚本：7 项全量校验（视频/帧图/PTS/Rubric 一致性）
│   ├── api_client.py                    # OpenAI 兼容 API 客户端与 JSON 修复重试封装
│   ├── evaluate.py                      # 自动化评测打分器（时序分割 + Judge 临床核查）
│   └── run_baseline.py                  # 脱敏基准模拟器（滑动窗口观察 -> 阶段归并）
├── tests/                               # [Git 追踪] 离线单元测试
│   └── test_evaluate.py                 # JSON 修复、Validity Gate、时序与临床算分单测
└── outputs/                             # [Git 忽略] 模拟运行与评测输出缓存（pred_case / eval_report）
```

---

### 1.4 格式化数据 Schema 与示例

#### 1.4.1 `dataset_index.json`（数据集总索引）

汇总 Benchmark 收录的全部病例元数据与完整性摘要：

```json
{
  "benchmark_name": "laparoscopic_surgery_benchmark",
  "schema_version": "1.0.0",
  "sampling_hz": 5,
  "cases": [
    {
      "case_id": "case_255",
      "procedure_name_zh": "腹腔镜胆囊切除术",
      "video_count": 7,
      "total_duration_sec": 4302.832,
      "total_source_frames": 97811,
      "total_5hz_frames": 21517,
      "phase_count": 25,
      "key_event_count": 0,
      "gt_case_file": "case_255/gt_case.json",
      "frames_manifest_file": "case_255/gt_frames_5hz.jsonl",
      "gt_case_sha256": "<sha256>",
      "gt_rubric_file": "case_255/gt_eval_rubric.json",
      "gt_rubric_sha256": "<sha256>"
    }
  ]
}
```

#### 1.4.2 `gt_case.json`（病例级区间与事件真值）

使用半开区间约定 `[start, end)`；下例中的视频元信息、阶段名称与临床备注均取自 `case_255` 实测数据：

```json
{
  "schema_version": "1.0.0",
  "case_id": "case_255",
  "procedure_name_zh": "腹腔镜胆囊切除术",
  "sampling_hz": 5,
  "raw_excel_file": "human_label/病例255-腹腔镜胆囊切除术标注.xlsx",
  "raw_excel_sha256": "<sha256>",
  "videos": [
    {
      "video_index": 1,
      "video_id": "VID001",
      "video_file": "videos/2023-06-12_233858_VID001.mp4",
      "sha256": "<sha256>",
      "timeline_file": "timelines/VID001.timeline.json",
      "width": 1920,
      "height": 1080,
      "duration_sec": 648.584,
      "source_frame_count": 14745,
      "sampled_5hz_count": 3243,
      "global_time_offset_sec": 0.0,
      "global_source_frame_offset": 0,
      "global_5hz_idx_offset": 0,
      "annotated_end_sec": 648.0,
      "unannotated_tail": {
        "start_sec": 648.0,
        "end_sec": 648.584,
        "start_source_frame": 14732,
        "end_source_frame": 14745,
        "start_5hz_idx": 3240,
        "end_5hz_idx": 3243,
        "reason": "human_integer_second_truncation"
      }
    }
  ],
  "phases": [
    {
      "phase_id": "case_255_VID001_P01",
      "global_seq": 1,
      "video_index": 1,
      "video_id": "VID001",
      "phase_name_zh": "建立戳孔布局",
      "note_zh": "该手术患者为四孔法腹腔镜胆囊切除术，脐部观察孔在视频开始前已建立。视频中分别建立了剑突下主操作孔，右锁骨中线为副操作孔，右侧腋前线为助手操作孔。",
      "local_time": {
        "start_hms": "00:00:00",
        "end_hms": "00:05:45",
        "start_sec": 0.0,
        "end_sec": 345.0
      },
      "global_time": {
        "start_sec": 0.0,
        "end_sec": 345.0
      },
      "source_frames": {
        "start_frame": 0,
        "end_frame": 7844
      },
      "frames_5hz": {
        "start_idx": 0,
        "end_idx": 1725,
        "count": 1725
      },
      "source_ref": {
        "sheet": "手术阶段",
        "row": 12
      }
    }
  ],
  "key_events": []
}
```

#### 1.4.3 `gt_eval_rubric.json`（固化阶段映射与四槽位评分细则）

与 `gt_case.json` 中的 `phases[]` 通过 `phase_id` 严格 1 对 1 绑定；下例取自 `case_255_VID004_P01`：

```json
{
  "schema_version": "1.0.0",
  "case_id": "case_255",
  "procedure_code": "laparoscopic_cholecystectomy",
  "procedure_name_zh": "腹腔镜胆囊切除术",
  "locked": true,
  "raw_excel_sha256": "<sha256>",
  "phases": [
    {
      "phase_id": "case_255_VID004_P01",
      "global_seq": 12,
      "video_id": "VID004",
      "standard_phase_code": "P4_vessel_duct_transection",
      "raw_phase_name_zh": "暴露胆囊动脉并离断",
      "raw_note_zh": "完全暴露并裸化胆囊动脉，使用血管夹夹闭其远近端，使用剪刀离断胆囊动脉。该步骤是腹腔镜胆囊切除术中关键步骤。",
      "slots": {
        "step_intent": [
          {
            "item_id": "S1_1",
            "exact_1_0": "完全暴露裸化胆囊动脉并夹闭剪断",
            "partial_0_5": "笼统描述处理胆囊三角血管，未明确离断胆囊动脉"
          }
        ],
        "anatomy": [
          {
            "item_id": "S2_1",
            "exact_1_0": "胆囊动脉",
            "partial_0_5": "未定名血管/动脉分支，未误认为胆囊管"
          }
        ],
        "instruments": [
          { "item_id": "S3_1", "exact_1_0": "血管夹 / 施夹器", "partial_0_5": null },
          { "item_id": "S3_2", "exact_1_0": "剪刀（腔镜剪）", "partial_0_5": null }
        ],
        "actions_findings": [
          { "item_id": "S4_1", "exact_1_0": "完全暴露并裸化胆囊动脉", "partial_0_5": "一般性分离组织" },
          { "item_id": "S4_2", "exact_1_0": "使用血管夹夹闭胆囊动脉远近端", "partial_0_5": "识别出施夹但未体现远近端夹闭" },
          { "item_id": "S4_3", "exact_1_0": "使用剪刀剪断离断胆囊动脉", "partial_0_5": null }
        ]
      },
      "hallucination_rules": [
        { "rule_id": "H1", "type": "anatomical_confusion", "desc": "将离断对象误判为胆囊管或胆总管" },
        { "rule_id": "H2", "type": "action_instrument_fabrication", "desc": "将剪刀剪断误判为电钩/超声刀烧灼离断，或捏造装袋取物" },
        { "rule_id": "H3", "type": "complication_fabrication", "desc": "捏造动脉破裂大出血失控" }
      ]
    }
  ]
}
```

#### 1.4.4 `gt_frames_5hz.jsonl`（5 Hz 逐帧真值与输入清单）

每张 5 Hz 抽帧对应一行 JSON，既作为模型的统一输入图片列表，也作为帧级评测的真值对齐表：

```jsonl
{"case_id": "case_255", "video_id": "VID001", "sample_idx": 0, "global_sample_idx": 0, "image_path": "frames_5hz/VID001/000000.jpg", "width": 1920, "height": 1080, "source_frame": 0, "local_sec": 0.0, "global_sec": 0.0, "is_annotated": true, "phase_id": "case_255_VID001_P01", "phase_name_zh": "建立戳孔布局"}
{"case_id": "case_255", "video_id": "VID001", "sample_idx": 1, "global_sample_idx": 1, "image_path": "frames_5hz/VID001/000001.jpg", "width": 1920, "height": 1080, "source_frame": 5, "local_sec": 0.216, "global_sec": 0.216, "is_annotated": true, "phase_id": "case_255_VID001_P01", "phase_name_zh": "建立戳孔布局"}
...
{"case_id": "case_255", "video_id": "VID001", "sample_idx": 3240, "global_sample_idx": 3240, "image_path": "frames_5hz/VID001/003240.jpg", "width": 1920, "height": 1080, "source_frame": 14732, "local_sec": 648.016, "global_sec": 648.016, "is_annotated": false, "phase_id": null, "phase_name_zh": null}
```

#### 1.4.5 `gt_summary.csv`（扁平人工核对表）

包含字段：`case_id`, `record_type`（`phase` / `key_event`）, `global_seq`, `video_index`, `video_id`, `start_hms`, `end_hms`, `duration_sec`, `global_start_sec`, `global_end_sec`, `start_5hz_idx`, `end_5hz_idx`, `name_zh`, `note_zh`, `source_sheet`, `source_row`。使用 `utf-8-sig` 编码导出，便于直接在 Excel 中打开复核。

---

### 1.5 自动化构建与质控校验（QC）清单

格式化流水线每次生成或更新病例真值后，必须通过以下 7 项硬性校验（由 `benchmark/tools/validate_gt.py` 执行）：

1. **分片数量匹配校验**：Excel `手术阶段` 中非空视频分块数必须与 `videos/` 下的源 MP4 文件数一致，且按文件名排序一一对应。
2. **文件完整性校验**：`gt_formatted/<case_id>/videos/*.mp4` 与 `human_gt_raw/<case_id>/video/*.mp4` 的 `SHA256`、`raw_excel_sha256` 及 `dataset_index.json` 指纹必须完全一致。
3. **时间戳单调性与连续性校验**：同一视频分片内，`phases[0].local_time.start_sec == 0.0`，且相邻两条阶段严格满足 `prev.end_sec == next.start_sec`、`source_frames` 与 `frames_5hz` 区间无缝衔接。
4. **时长上界校验**：每段视频最后一个阶段的 `end_sec <= video.duration_sec`；所有 `key_events` 时间点落在 `[0, video.duration_sec]` 内。
5. **抽帧图片与清单一致性校验**：`frames_5hz/` 下的 JPEG 文件数量、相对路径、原始分辨率（`width × height`）必须与 `gt_frames_5hz.jsonl` 及 `gt_case.json` 中的 `sampled_5hz_count` 完全吻合，且所有图片均无损坏。
6. **源帧 PTS 单调性与可解码一致性校验**：校验 `timeline.json` 的 PTS 严格递增，并与 `ffprobe -show_frames` 实际可解码帧数及每帧 PTS 完全一致（误差 $\le 10^{-5}$ 秒）。
7. **评分细则一致性校验**：`gt_eval_rubric.json` 必须处于 `locked == true` 状态，与 `benchmark/rubrics/<case_id>.rubric.json` 及 `dataset_index.json` 摘要一致；`standard_phase_code` 必须属于 `benchmark/schemas/phase_taxonomy.json` 合法枚举；所有 `phase_id`、`raw_phase_name_zh`、`raw_note_zh` 必须与 `gt_case.json` 逐条完全一致，四槽位与幻觉红线结构合法且 `item_id` / `rule_id` 唯一。

---

## 2. 评测任务与打分指标设计

### 2.1 全集评测范围与合法性门禁（Full-Set & Validity Gate）

- **全集统一评测（Full-Set）**：不设抽样小集与双轨榜单，直接以收录病例的全部视频分片作为统一测试基准，同时检验模型在长程手术（例如 `case_255` 7 段共 71.7 分钟）上的局部识别与跨分片连贯性。
- **算分前合法性清洗门禁（Validity Gate）**：
  - 所有 `is_annotated == true` 的 5 Hz 有效帧均强制参与评测；各视频末尾的 `is_annotated == false` 尾帧不参评。
  - 若模型预测区间存在时间倒挂（`start_sec >= end_sec`）、越出视频总时长、或非法阶段代码，门禁程序先将其截断或丢弃；若相邻预测区间重叠，后段或重叠冲突部分按规则裁剪以保证帧级单标签映射唯一；**未被任何合法预测区间覆盖的有效帧统一记为 `UNLABELED`**。
  - **不重复扣分原则**：不将「完整性」单列为重复加权项。凡模型漏标的 `UNLABELED` 帧，在时序分割中直接判错（拉低 `Macro-F1` 与 `Segmental F1@25`），在临床内容核查中受时间覆盖系数 $c_k$ 等比例折减。`unlabeled_ratio`、格式错误率、运行时长及 API 花费仅作为**工程诊断附注**展示。

---

### 2.2 标准手术阶段大类体系（`phase_taxonomy.json`）

当前面向腹腔镜胆囊切除术（`laparoscopic_cholecystectomy`）设立 **8 个互斥视觉手术阶段大类**（另有保留码 `UNLABELED` 表示漏标）。该体系既对齐临床逻辑，又将术中止血/清理/排烟单列为 `P7`，防止其被合并掩盖：

| 标准阶段码 (`standard_phase_code`) | 中文名称 | 临床判定边界 | `case_255` 对应阶段数 |
|---|---|---|---:|
| `P1_port_placement` | 建立戳孔与手术入路 | 腹壁穿刺置入各操作套管（Trocar），完成多孔布局 | 1 |
| `P2_adhesiolysis` | 胆囊周围粘连分离 | 分离大网膜、肠管或腹壁与胆囊周围粘连以显露胆囊 | 1 |
| `P3_calot_dissection` | 胆囊三角解剖与管道裸化 | 解剖前后三角、游离裸化并辨认胆囊管/动脉及胆总管关系（含预施夹，不含实质离断） | 5 |
| `P4_vessel_duct_transection` | 血管与胆囊管夹闭/凝闭及离断 | 对静脉分支、胆囊动脉或胆囊管实施电凝/施夹并实质离断 | 4 |
| `P5_gallbladder_bed_dissection` | 胆囊床游离与胆囊切除 | 顺行或逆行将胆囊从胆囊床剥离直至完全游离切下 | 4 |
| `P6_specimen_retrieval` | 标本装袋与取出 | 离体胆囊装入一次性取物袋（含移镜配合观察）并经戳孔取出 | 2 |
| `P7_hemostasis_cleaning_evacuation` | 术中止血、冲洗清理与排烟 | 独立成段的出血止血、吸引排净大量烟雾、或切除后清理术野 | 5 |
| `P8_final_inspection_closure` | 终末术野复查、防粘连处理与撤镜拔管 | 标本取出后复查渗血胆漏、涂抹防粘连材料、拔管排气撤镜 | 3 |

---

### 2.3 模块一：宏观时序分割分（$S_{\text{temporal}}$，0–100，纯确定性计算）

将模型预测区间投影到各视频的 `is_annotated == true` 5 Hz 采样帧序列上（每秒 5 帧），由 Python 确定性代码计算以下 3 项指标：

1. **边界容差宏平均 F1（$\text{Macro-F1}_{\pm 5\text{s}}$）**
   - 在人类专家每个阶段切换边界前后 **±5 秒（±25 个 5 Hz 帧）** 的缓冲带内，只要模型预测标签与切换前 GT 阶段或切换后 GT 阶段之一匹配，即判定该帧命中，消除人工卡表整秒操作带来的天然边界模糊；缓冲带外严格精确比对（`UNLABELED` 恒判错）。
   - 对全病例实际出现的所有标准阶段大类分别计算 F1 后取宏平均，防止长阶段淹没短时关键阶段。
2. **区间级防抖动 F1（$\text{Segmental F1@25}$）**
   - 将连续相同 `standard_phase_code` 的有效帧合并为区间（跨视频分片各自独立切分再全病例汇总统计，跳过 `UNLABELED` 区间）。
   - 对每个标准阶段类别分别做预测区间与 GT 区间的贪心最大交并比匹配：当时间交并比 $\text{tIoU} \ge 0.25$ 时记为 1 个真阳性（TP），多余的预测碎片计为假阳性（FP），未匹配的 GT 区间计为假阴性（FN），计算类别宏观 F1。该指标专门惩罚模型在阶段内部每隔数秒反复跳变的碎片化噪声。
3. **阶段顺序编辑得分（$\text{EditScore}$）**
   - 将每段视频的逐帧阶段序列按相邻去重压缩为状态转移序列（例如 `[P7, P3, P3]`），计算预测转移序列 $A$ 与 GT 转移序列 $B$ 之间的归一化 Levenshtein 编辑得分：
     $$\text{EditScore} = 1 - \frac{\text{Levenshtein}(A, B)}{\max(|A|, |B|)}$$
     多段视频按阶段转移长度加权或取均值，考核宏观手术流程顺序是否正确。

**宏观时序分割总分**：
$$S_{\text{temporal}} = 100 \times \left(0.5 \cdot \text{Macro-F1}_{\pm 5\text{s}} + 0.3 \cdot \text{Segmental F1@25} + 0.2 \cdot \text{EditScore}\right)$$

---

### 2.4 模块二：临床内容核查分（$S_{\text{clinical}}$，0–100，固化 Rubric + 结构化 Judge）

为解决同义词表述差异、切分粒度差异、词面凑词伪命中与加权主观性，临床内容评测采用**「时间区间聚合 + 关系绑定四槽位三档赋分 + 阶段语义自洽系数 $\alpha_k$ + 三类幻觉红线扣分 + 严格分工（Judge 判离散档位，Python 做全部算术）」**机制：

1. **时间对齐与覆盖系数（解决过切/合并粒度差异）**
   - 对第 $k$ 个 GT 阶段区间 $G_k = [a_k, b_k)$（同视频分片内，$k=1,\dots,M$），筛选与其有效重叠的模型预测段集合 $P(G_k)$：
     $$P(G_k) = \left\{ p \;\middle|\; |p \cap G_k| \ge 2.0\text{s} \;\lor\; \frac{|p \cap G_k|}{|p|} \ge 0.30 \right\}$$
     （过滤掉因边界偏移 1 秒而误入的邻近阶段，防止误触发幻觉扣分。）
   - 将 $P(G_k)$ 中各预测段的时间范围、标准阶段名、细粒度 `phase_name_zh` 与 `description_zh` 按时间顺序聚合为该时段模型的完整描述；并计算有效时间覆盖系数：
     $$c_k = \frac{\left|\bigcup_{p \in P(G_k)} (p \cap G_k)\right|}{b_k - a_k} \in [0, 1]$$
     若 $P(G_k)$ 为空，则直接判 $c_k = 0$，该阶段内容分记 $0$ 分（无需调用 Judge）。

2. **关系绑定四槽位正向核查（三档离散赋分：`1.0 / 0.5 / 0.0`）**
   - 每个阶段的 `gt_eval_rubric.json` 固定包含 4 个语义槽位：
     - **`step_intent`（子步骤意图）**：本段具体临床目的是否准确；
     - **`anatomy`（解剖目标）**：阶段名与备注点名的解剖器官、管道或孔位是否准确；
     - **`instruments`（器械与耗材）**：明确点名的手术器械、血管夹或纱布/取物袋等材料是否准确（若专家原文未指定器械，该槽位为空，不计入分母）；
     - **`actions_findings`（核心动作与现象）**：操作方式、夹子计数、出血/烟雾等术中关键现象是否准确。
   - **关系绑定计分原则（Role-Bound Slot Scoring）**：严禁对 `anatomy` 与 `instruments` 做孤立关键词命中计分——只有当解剖结构或器械在预测文本中**绑定了正确的动作角色、器械–目标配对关系、因果先后顺序与结果极性**时才允许得分；若词面虽出现但主谓宾颠倒、张冠李戴（如器械作用到错误解剖结构）、因果倒置或否定/完成极性相反，一律判 `0.0`。`step_intent` 与 `actions_findings` 同样必须核查主客体、因果顺序与结果极性。
   - **Judge 模型的核查职责**：在 `temperature=0` 且强制 JSON 输出约束下，仅对照 `gt_eval_rubric.json` 逐条判定该阶段模型聚合文本对每个非空核查项 `item_id` 的命中档位 $s_i \in \{1.0, 0.5, 0.0\}$（当该项未定义 `partial_0_5` 时仅允许 `1.0` 或 `0.0`），并摘录命中/冲突的预测原文依据。
   - 该阶段基础内容召回分（Python 计算，所有非空核查项等权均值）：
     $$R_k = \frac{1}{N_k} \sum_{i=1}^{N_k} s_i \in [0, 1]$$

3. **阶段整体语义自洽系数（$\alpha_k \in \{1.0, 0.5, 0.0\}$，防词面命中而句意颠倒）**
   - Judge 结合 `gt_reference` 与按时间顺序排列的聚合预测文本 `model_predictions_in_span`，对本阶段整体句意与时序逻辑自洽度给出离散三档判定：
     - **`1.0`（语义完全自洽）**：主谓宾配对、关键动作先后因果顺序（如先暴露/施夹再剪断）及结果极性完全准确，各预测子段之间无自相矛盾或荒谬混杂；
     - **`0.5`（局部自洽但掺杂混乱）**：部分预测子段的核心操作与逻辑正确，但同一 GT 阶段时段内混入了前后矛盾、顺序错乱或明显荒谬的其他子段描述；
     - **`0.0`（核心句意错误/颠倒 — 一票否决）**：出现主谓宾角色颠倒、不可逆步骤因果顺序反转（如先剪断血管再施夹）、否定/完成极性反转，或整段语义完全违背外科逻辑，直接将该阶段临床得分归零。

4. **三类严重临床幻觉红线（通用定义 + 阶段高危点，防堆砌作弊）**
   - 每条幻觉红线同时采用**通用临床定义**与该阶段在 `gt_eval_rubric.json` 中配置的**典型高危陷阱（`desc`）**：
     - `H1 (anatomical_confusion)`：将主要操作目标误判为冲突的器官、血管或管道；
     - `H2 (action_instrument_fabrication)`：捏造未执行的不可逆操作（施夹、离断管道、缝合、装袋）或看错关键主器械；
     - `H3 (complication_fabrication)`：在无出血/胆漏时段捏造突发并发症抢救，或在出血止血时段声称术野完全洁净无血。
   - Judge 对每条红线判定 `triggered: true / false` 并给出原文依据。触发次数 $H_k = \sum_{r} \mathbb{I}(\text{triggered}_r)$。每触发 1 条红线扣除该阶段得分的 **30%**（最低扣至 0）：
     $$S_{\text{content}, k} = c_k \cdot \alpha_k \cdot R_k \cdot \max(0, 1 - 0.3 \cdot H_k) \in [0, 1]$$

5. **全病例临床内容总分（按阶段条数等权平均）**
   - 为避免长达数百秒的常规分离阶段稀释数十秒的血管/胆囊管离断与出血止血等高价值步骤，按全病例 $M$ 个阶段等权平均：
     $$S_{\text{clinical}} = \frac{100}{M} \sum_{k=1}^{M} S_{\text{content}, k}$$
   - 同时输出四个槽位各自的加权平均得分（按 $c_k \cdot \alpha_k$ 折算）、全片平均语义自洽系数 `mean_coherence_alpha_k` 及幻觉触发率 $\text{hallucination\_rate} = \frac{1}{M}\sum_{k=1}^{M} \mathbb{I}(H_k > 0)$。

---

### 2.5 可选模块：关键事件点检出（`key_events`）

- **触发条件**：仅当 `gt_case.json` 中的 `key_events` **非空**时启用；对于 `case_255` 等未单独填写 `关键事件` 页的病例（`key_events == []`），自动跳过该项（报告中标为 `null`），避免把模型合理检出的关键时刻误判为假阳性。
- **计分方法**：同视频分片内、同事件类别（`出血`、`止血`、`夹闭/切断`、`取标本`、`镜头拔出体外`）之间按时间差绝对值最小化做一对一二分图匹配，时间容差分别为 `±5s` 和 `±10s`，计算 `Point-F1@±5s` 与 `Point-F1@±10s`。

---

### 2.6 综合总分与并列输出要求

- **综合总分公式**（试行权重：时序 0.4 + 临床内容 0.6）：
  $$S_{\text{overall}} = 0.4 \cdot S_{\text{temporal}} + 0.6 \cdot S_{\text{clinical}}$$
- **强制并列输出**：评测报告与对比榜单中**必须同时输出 `overall_score`、`temporal_score` 和 `clinical_score`**（以及各子项指标与逐阶段评分明细），不得仅输出单一总分而掩盖「阶段框选准但写错器械」或「内容全对但时间漂移严重」的差异。

---

## 3. 被测模型输入输出协议与评测流程

### 3.1 被测模型输入协议（Input Contract）

评测框架向被测模型提供脱敏后的输入视图，允许两类等价输入形态（同时允许向被测系统提供术式名称先验 `procedure_name_zh`，不强制向被测系统传入任何标准阶段词表，被测系统可自行接入医学教材或手术指南）：
1. **5 Hz 图像序列模式（默认）**：读取 `frames_5hz/<video_id>/*.jpg` 及 `gt_frames_5hz.jsonl` 中的坐标信息（仅保留 `video_id`, `sample_idx`, `image_path`, `width`, `height`, `source_frame`, `local_sec`）。**严格禁止向被测模型传入 `is_annotated`、`phase_id`、`phase_name_zh`、`gt_case.json`、`gt_eval_rubric.json` 或 `gt_summary.csv`。**
2. **原生视频流模式**：直接读取 `videos/*.mp4`，按视频真实播放时间输出对应分片的阶段起止秒数。

被测模型可使用任意内部工程策略（如滑动窗口推理 + 跨窗合并、4×4/2×2 拼图、医学指南增强、多轮反思或 Agent 工作流），最终统一汇总为单份预测文件 `pred_case.json`。

---

### 3.2 被测模型统一输出契约（`pred_case.json`）

被测模型无需按固定阶段枚举码输出，只需输出自由文本的阶段起止时间、阶段名与操作描述：

```json
{
  "schema_version": "1.0.0",
  "case_id": "case_255",
  "model_name": "gemini-4-argon",
  "target_videos": ["VID004"],
  "phases": [
    {
      "video_id": "VID004",
      "start_sec": 0.0,
      "end_sec": 182.4,
      "phase_name_zh": "暴露并夹闭离断胆囊动脉",
      "description_zh": "电钩游离裸化胆囊动脉后，使用施夹器在动脉近远端施夹夹闭，随后用腔镜剪刀将胆囊动脉剪断。"
    }
  ],
  "key_events": [],
  "run_metadata": {
    "input_mode": "frames_5hz_stride2_grid4x4",
    "prompt_tokens": 1250000,
    "completion_tokens": 68000,
    "wall_time_sec": 420.5
  }
}
```

字段要求：
- `phases[]` 必填字段：`video_id`（必须匹配 `gt_case.json`）、`start_sec` / `end_sec`（分片内局部秒数，`0 <= start_sec < end_sec`）、`phase_name_zh`（非空中文阶段名）、`description_zh`（非空中文操作、器械与解剖描述）。（`standard_phase_code` 为可选项；未提供时由评测器内部自动映射至 `phase_taxonomy.json`。）
- `target_videos` 可选：声明本次推理覆盖的分片子集（如 `["VID004"]`）；省略时默认按整例全分片评测。
- `key_events[]` 可选：含 `video_id`、`sec`、`event_type_zh`、`description_zh`。
- `run_metadata` 可选：记录输入模式、Token 用量、费用与耗时，用于诊断输出（不参与质量打分）。

---

### 3.3 评测报告输出契约（`eval_report.json`）与标准执行流程

#### 评测执行流程
1. **阶段 1（GT 准备与校验）**：运行 `format_gt.py`、`build_rubric.py` 与 `validate_gt.py` 确认 `gt_formatted/<case_id>/` 通过全部 7 项 QC。
2. **阶段 2（被测系统推理）**：被测流水线（或参考基线 `benchmark/tools/run_baseline.py`）读取脱敏后的 `frames_5hz/` 或 `videos/`，生成符合 3.2 契约的 `pred_case.json`：
   ```bash
   .venv/bin/python benchmark/tools/run_baseline.py \
     --case case_255 --videos VID004 --model gemini-4-argon \
     --output benchmark/outputs/vid004_baseline
   ```
3. **阶段 3（自动化评分）**：运行 `benchmark/tools/evaluate.py`，先过 Validity Gate 清洗并由评测器内部将自由文本阶段映射至 `phase_taxonomy.json` 计算 `temporal_metrics`，随后并发调用 Judge 模型（`temperature=0`）完成四槽位与幻觉红线判定并汇总 `clinical_metrics`，生成 `eval_report.json`、`eval_summary.md` 与可视化看板图 `eval_scores.png`：
   ```bash
   .venv/bin/python benchmark/tools/evaluate.py \
     --case case_255 --pred benchmark/outputs/vid004_baseline/pred_case.json \
     --judge-model gemini-4-argon
   ```

#### `eval_report.json` 结构规范

```json
{
  "schema_version": "1.0.0",
  "case_id": "case_255",
  "model_name": "gemini-4-argon-pipeline-v1",
  "judge_model": "<fixed-judge-model>",
  "overall_score": 81.4,
  "temporal_score": 78.5,
  "clinical_score": 83.3,
  "score_weights": {
    "temporal": 0.4,
    "clinical": 0.6
  },
  "temporal_metrics": {
    "relaxed_macro_f1_5s": 0.842,
    "segmental_f1_25": 0.715,
    "edit_score": 0.748
  },
  "clinical_metrics": {
    "slot_scores": {
      "step_intent": 0.89,
      "anatomy": 0.84,
      "instruments": 0.81,
      "actions_findings": 0.78
    },
    "hallucination_rate": 0.08,
    "hallucination_count": 2,
    "mean_coverage_c_k": 0.965,
    "mean_coherence_alpha_k": 0.96
  },
  "key_event_metrics": null,
  "diagnostics": {
    "strict_frame_acc": 0.791,
    "unlabeled_ratio": 0.012,
    "invalid_segments_dropped": 0,
    "overlap_trimmed_count": 0,
    "estimated_cost_usd": 3.18,
    "wall_time_sec": 420.5
  },
  "per_phase_details": [
    {
      "phase_id": "case_255_VID004_P01",
      "coverage_c_k": 1.0,
      "coherence_alpha_k": 1.0,
      "coherence_reason": "主谓宾配对与先夹闭后剪断因果顺序完全自洽",
      "raw_recall_r_k": 1.0,
      "hallucinations_triggered": [],
      "phase_content_score": 1.0,
      "matched_pred_segments": 1,
      "item_results": [],
      "hallucination_results": []
    }
  ]
}
```
