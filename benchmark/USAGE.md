# 腹腔镜手术视频标注 Benchmark 使用指南

本文档面向**被测标注系统开发者**与**评测执行者**，说明如何使用本 Benchmark、被测系统应遵循的输入/输出数据格式规范，以及自动化测评打分方法。本 Benchmark 现同时支持两大模式：
- **临床专家标注模式（`clinical`）**：例如 `case_255`（5 Hz 图像 + 临床自然语言四槽位/自洽/幻觉评分），设计细节见 [README.md](./README.md)；
- **CholecT50 细粒度三元组模式（`cholect50`）**：50 台 1 Hz 胆囊切除术视频，支持 7 阶段分割 + `<Instrument, Verb, Target>` 动作三元组与确定性高危幻觉评分，架构与公式细节见 [CHOLECT50_DESIGN.md](./CHOLECT50_DESIGN.md)。

```mermaid
flowchart LR
    IN["读取脱敏输入视图\n(frames_5hz / frames_1hz / videos + 术式先验)"]
    SUT["你的被测标注系统\n(或 run_baseline.py)"]
    PRED["输出 pred_case.json\n(phases[] + 可选 actions[] 数字/三字段)"]
    EVAL["运行 evaluate.py\n(双轨门禁 + 确定性/Judge 评分)"]
    OUT["查看评测结果\n(eval_scores.png + eval_summary.md + eval_report.json)"]

    IN --> SUT --> PRED --> EVAL --> OUT
```

---

## 一、环境准备与 Benchmark 使用方式

### 1.1 Python 环境与 API 密钥配置

在仓库根目录执行全部命令，统一使用项目自带虚拟环境 `.venv/bin/python`：

```bash
cd /aifs4su/hansirui_3rd/zhourui/laparoscopic_surgery_label
```

`run_baseline.py` 与 `evaluate.py` 通过 OpenAI 兼容接口调用大模型（默认网关 `https://api3.xhub.chat/v1`，默认模型 `gemini-4-argon`）。请通过环境变量或仓库根目录下的 `.env` 文件传入 API Key（**严禁将真实密钥写入代码或提交到文档**）：

- **密钥读取优先级**：`BENCHMARK_API_KEY` > `XHUB_API_KEY` > `ANNOTATION_API_KEY` > `OPENAI_API_KEY`
- **接口地址读取优先级**：`BENCHMARK_BASE_URL` > `XHUB_BASE_URL` > 默认 `https://api3.xhub.chat/v1`

方式 A（在终端临时导出环境变量）：

```bash
export BENCHMARK_API_KEY="sk-your-api-key"
```

方式 B（写入仓库根目录 `.env` 文件，脚本自动加载）：

```dotenv
XHUB_API_KEY=sk-your-api-key
```

---

### 1.2 标准用法一：评测你自己的被测标注系统

当你的标注系统按第 二 章契约生成 `pred_case.json` 后，直接调用 `benchmark/tools/evaluate.py` 完成评测：

```bash
.venv/bin/python benchmark/tools/evaluate.py \
  --case case_255 \
  --pred path/to/pred_case.json \
  --out-dir benchmark/outputs/my_model_eval \
  --judge-model gemini-4-argon
```

运行完成后，查看输出目录下的：
- `eval_scores.png`：可视化评测看板图（三大核心总分卡片、分项条形图、GT vs 预测时序对比色带及逐阶段自洽/幻觉明细）；
- `eval_summary.md`：人类可读的分数总览、分项诊断与逐阶段评分明细表（顶部自动嵌入 `eval_scores.png`）；
- `eval_report.json`：机器可读的全量指标、归一化预测段与每条槽位/幻觉依据。

#### `evaluate.py` 全部命令行参数

| 参数 | 必填 | 默认值 | 说明 |
|---|---|---|---|
| `--case` | 是 | 无 | 病例 ID，例如 `case_255` 或 `cholect50` |
| `--pred` | 是 | 无 | 被测系统生成的 `pred_case.json` 路径 |
| `--out-dir` | 否 | `--pred` 所在目录 | 报告 (`eval_report.json` / `eval_summary.md` / `eval_scores.png`) 与缓存目录 |
| `--judge-model` | 否 | `gemini-4-argon` | 用于自由文本阶段归类、临床槽位核查（或 `cholect50` 未命中词条转换）的裁判模型 |
| `--mode` | 否 | `auto` | 评测模式：`auto`（自动由 `gt_case.json` 识别）、`clinical` 或 `cholect50` |
| `--action-mode` | 否 | `auto` | CholecT50 `actions[]` 解析路径：`auto`（按字段自动分流）、`numeric`（0 LLM 直评）或 `text`（三字段文本先转数字再评并落盘 `converted_pred_case.json`） |
| `--hallucination-lambda` | 否 | `0.5` | CholecT50 确定性幻觉惩罚系数 $\lambda$（方式 A：$p_{\text{hal}} = \max(0, 1 - \lambda \cdot H_{\text{rate}})$） |
| `--cholect50-spec` | 否 | `benchmark/schemas/cholect50_spec.json` | CholecT50 词表、三元组映射与标准数据划分规范路径 |
| `--videos` | 否 | 沿用 `pred_case.json` 的 `target_videos`，若省略则评整例全部分片 | 指定参评视频分片，逗号分隔，例如 `VID004` 或 `VID12,VID78`（与 `--split` 互斥） |
| `--split` | 否 | 未设置（同 `--videos` 省略逻辑） | 按标准划分控制评测子集：`all\|full`（任何模式全量）或 `val\|validation\|test\|val_test\|train`（`cholect50` 对齐 Val 5 台 / Test 10 台） |
| `--base-url` | 否 | `BENCHMARK_BASE_URL` / `https://api3.xhub.chat/v1` | 覆盖 OpenAI 兼容接口 `/v1` 基础地址 |
| `--concurrency` | 否 | `4` | 并发调用 Judge API 的线程数 |
| `--quiet` | 否 | 关闭（显示进度） | 关闭 `stderr` 上的分步提示与进度条输出 |
| `--gt-root` | 否 | `benchmark/gt_formatted` | 格式化真值根目录 |
| `--taxonomy` | 否 | `benchmark/schemas/phase_taxonomy.json` | 标准阶段大类词表路径 |

---

### 1.3 标准用法二：运行内置基线 `run_baseline.py` 跑通全流程

仓库内置了参考基线 `benchmark/tools/run_baseline.py`（严格遵守脱敏白名单加载输入，采用「32 秒滑窗 4×4 拼图观察 → 视频级阶段合并」两步法推理）。为将 `VID001` 留作后续系统设计时的可选上下文分片，**默认禁止评测 `VID001`**，推荐在 `VID002`–`VID007` 上运行：

```bash
# 1. 运行基线推理（以 VID002 为例，输出 pred_case.json）
.venv/bin/python benchmark/tools/run_baseline.py \
  --case case_255 \
  --videos VID002 \
  --model gemini-4-argon \
  --output benchmark/outputs/vid002_baseline

# 2. 对基线产物运行评测（可改 --judge-model 为 gpt-4o 等其他裁判模型）
.venv/bin/python benchmark/tools/evaluate.py \
  --case case_255 \
  --pred benchmark/outputs/vid002_baseline/pred_case.json \
  --judge-model gemini-4-argon

# 3. 查看 Markdown 报告
cat benchmark/outputs/vid002_baseline/eval_summary.md
```

若要一次性评测除 `VID001` 外的全部分片，传入 `--videos VID002,VID003,VID004,VID005,VID006,VID007`。

#### `run_baseline.py` 常用参数

| 参数 | 必填 | 默认值 | 说明 |
|---|---|---|---|
| `--case` | 是 | 无 | 病例 ID，例如 `case_255` 或 `cholect50` |
| `--output` | 是 | 无 | 输出目录（生成 `pred_case.json` 与 `window_cache/`） |
| `--videos` | 否 | `VID004`（未传 `--split` 时） | 待标注视频分片列表，逗号分隔（与 `--split` 互斥） |
| `--split` | 否 | 未设置 | 按标准划分选择待标注视频：`all\|full`（全量）或 `cholect50` 下的 `val\|test\|val_test\|train` |
| `--cholect50-spec` | 否 | `benchmark/schemas/cholect50_spec.json` | CholecT50 划分与规范文件 |
| `--model` | 否 | `gemini-4-argon` | 被测视觉语言模型名称 |
| `--window-sec` | 否 | `32.0` | 滑动观测窗口时长（秒；搭配 `8x8` 1 Hz 时常设为 `64`） |
| `--sample-stride` | 否 | `cholect50` 为 `1`（`1 Hz`），`clinical` 为 `2`（`2.5 Hz`） | 相对输入帧流的抽帧步长 |
| `--grid` | 否 | `4x4` | 拼图网格布局：`2x2`（4 帧 `640×360`）、`4x4`（16 帧 `384×216`）或 `8x8`（64 帧 `192×108`） |
| `--emit-actions` / `--no-emit-actions` | 否 | `cholect50` 自动开启，`clinical` 自动关闭 | 控制是否在滑窗输出中生成结构化三字段 `actions[]` |
| `--concurrency` | 否 | `4` | 窗口并发推理线程数 |
| `--no-procedure-name` | 否 | 关闭（传入先验） | 禁止向基线传入术式名称先验 `procedure_name_zh` |
| `--allow-vid001` | 否 | 关闭（禁止） | 允许在 `VID001` 上运行基线 |
| `--base-url` | 否 | 同环境变量/默认地址 | 覆盖 `/v1` 接口地址 |
| `--gt-root` | 否 | `benchmark/gt_formatted` | 格式化真值根目录 |

---

### 1.4 标准用法三：CholecT50 模式全流程与 `--split` 数据划分对齐

CholecT50（`--case cholect50`）共收录 50 台 `1 Hz` 完整胆囊切除术视频（共 `100,863` 帧），把宏观 7 阶段分割与 `<Instrument, Verb, Target>` 细微动作三元组彻底分离，并支持**模式 1（纯数字 ID 直评，0 LLM）**与**模式 2（三字段文本先转数字再评测）**。

#### 1) 用内置基线跑通单台或指定划分

```bash
# 示例 A：在单台验证视频 VID12 上用 8x8 拼图 + 64s 滑窗推理，同时输出 phases[] 与 actions[]
.venv/bin/python benchmark/tools/run_baseline.py \
  --case cholect50 \
  --videos VID12 \
  --grid 8x8 \
  --window-sec 64 \
  --concurrency 6 \
  --emit-actions \
  --output benchmark/outputs/cholect50_vid12_baseline

# 示例 B：按标准划分在 Validation（5 台）或 Test（10 台）批量推理（无需手写视频列表）
.venv/bin/python benchmark/tools/run_baseline.py \
  --case cholect50 --split val --grid 8x8 --window-sec 64 --emit-actions \
  --output benchmark/outputs/cholect50_val_baseline
```

#### 2) 运行 CholecT50 Benchmark 评测（模式 1 vs 模式 2）

```bash
# 模式 2（text）：被测系统输出三字段中英文 (instrument, verb, target)，先转数字并落盘 converted_pred_case.json 再算分
.venv/bin/python benchmark/tools/evaluate.py \
  --case cholect50 \
  --pred benchmark/outputs/cholect50_vid12_baseline/pred_case.json \
  --out-dir benchmark/outputs/cholect50_vid12_baseline/eval_text_mode \
  --action-mode text

# 模式 1（numeric）：被测系统已直接输出 triplet_id 或 (instrument_id, verb_id, target_id)
# 全程纯 Python 计算动作与三类幻觉分（0 LLM，若阶段自带 phase_id/standard_phase_code 则全流程 API 调用为 0）
.venv/bin/python benchmark/tools/evaluate.py \
  --case cholect50 \
  --pred path/to/numeric_pred_case.json \
  --out-dir benchmark/outputs/my_c50_test_eval \
  --split test \
  --action-mode numeric
```

#### 3) 标准 `--split` 划分速查表（与 Rendezvous 35/5/10 协议对齐）

[cholect50_spec.json](./schemas/cholect50_spec.json) 内置了标准划分。**即使你的 `pred_case.json` 包含全量 50 台视频的预测，传入 `--split` 后也会严格只抽取目标子集打分**（注意 `--split` 与 `--videos` 互斥）：

| `--split` 取值（别名） | 视频数 | 包含视频编号 | 适用场景 |
|---|---:|---|---|
| `all`（`full`） | 50 | 全部 `VID01`–`VID111` | 全量 50 台大一统评测 |
| `val`（`validation`, `valid`） | 5 | `VID08`, `VID12`, `VID29`, `VID50`, `VID78` | 5 台验证集快速调试与对齐 |
| `test` | 10 | `VID06`, `VID51`, `VID10`, `VID73`, `VID14`, `VID74`, `VID32`, `VID80`, `VID42`, `VID111` | 10 台标准测试集正式汇报 |
| `val_test`（`val+test`, `eval`） | 15 | 上述 `val` + `test` 合并 | 验证 + 测试 15 台联合评测 |
| `train` | 35 | 其余 35 台 | 仅训练集对照评测 |

---

### 1.5 缓存机制、离线自检与真值维护命令

1. **缓存与强制重跑**：
   - `run_baseline.py` 会在 `--output` 下创建 `window_cache/` 缓存滑窗观测与合并结果；
   - `evaluate.py` 会在 `--out-dir` 下创建 `judge_cache/`，按 `task`、`judge_model` 与完整请求内容 SHA256 缓存结果。若要强制重新请求大模型，只需指定新的 `--out-dir` 或删除对应的缓存子目录。
2. **评测器代码单元测试（离线，不消耗 API 额度）**：
   ```bash
   .venv/bin/python -m unittest discover -s benchmark/tests -v
   ```
3. **GT 真值数据集完整性校验**：
   ```bash
   .venv/bin/python benchmark/tools/validate_gt.py --case case_255
   .venv/bin/python benchmark/tools/validate_gt.py --case cholect50
   ```
4. **真值导入与维护（仅数据集维护者使用）**：
   ```bash
   # clinical 病例格式化与 Rubric 同步：
   .venv/bin/python benchmark/tools/format_gt.py --case <case_id>
   .venv/bin/python benchmark/tools/build_rubric.py --case <case_id> --init   # 生成草稿到 benchmark/rubrics/
   # 人工审校并将 locked 设为 true 后执行同步：
   .venv/bin/python benchmark/tools/build_rubric.py --case <case_id> --sync
   .venv/bin/python benchmark/tools/validate_gt.py --case <case_id>

   # CholecT50 零拷贝软链导入：
   .venv/bin/python benchmark/tools/import_cholect50.py
   ```

---

## 二、被测系统的数据格式规范

### 2.1 被测系统输入规范与真值防泄漏红线（Input Contract）

评测体系对「被测系统可见数据」与「隔离真值库」实行严格物理与字段隔离。

> [!CAUTION]
> **严禁读取真值黑名单**：任何被测标注系统在推理阶段**绝对禁止**读取以下文件或字段，否则视为真值泄漏（Benchmark 作弊）：
> - 文件黑名单：`gt_case.json`、`gt_eval_rubric.json`、`gt_summary.csv`、`benchmark/rubrics/*.rubric.json`、`benchmark/human_gt_raw/`，以及 CholecT50 源数据目录下的 `labels/*.json`；
> - `gt_frames_*.jsonl` 字段黑名单：`is_annotated`、`phase_id`、`phase_name_zh`、`standard_phase_code`、`triplets`、`is_empty_frame`。

#### 允许读取的三类输入视图

1. **`clinical` 5 Hz 原分辨率纯净图片序列模式（默认）**
   - 图片路径：`benchmark/gt_formatted/<case_id>/frames_5hz/<video_id>/000000.jpg`（`1920×1080` 纯净画面，无任何时间水印或边框）；
   - 帧索引清单：`benchmark/gt_formatted/<case_id>/gt_frames_5hz.jsonl`，但**只允许读取以下 7 个白名单字段**：
     `video_id`、`sample_idx`、`image_path`、`width`、`height`、`source_frame`、`local_sec`。
2. **`cholect50` 1 Hz 纯净 PNG 图片序列模式**
   - 图片路径：`benchmark/gt_formatted/cholect50/frames_1hz/<VID>/000000.png`（`854×480` 或 `1920×1080`，腹腔外隐私画面为纯黑帧）；
   - 帧索引清单：`benchmark/gt_formatted/cholect50/gt_frames_1hz.jsonl`，**只允许读取白名单字段**：`video_id`、`sample_idx`、`image_path`、`width`、`height`、`local_sec`。
3. **原生视频流模式（仅 `clinical` 病例提供 `.mp4`）**
   - 直接读取 `benchmark/gt_formatted/<case_id>/videos/*.mp4`（可配合 `timelines/<video_id>.timeline.json` 获取准确可解码帧 PTS 时间轴）。

#### 先验与外部知识规则

- **允许传入术式名称先验**：被测系统可从 `benchmark/gt_formatted/dataset_index.json` 读取 `procedure_name_zh`（例如 `"腹腔镜胆囊切除术"`）。
- **不约束词表、允许外部临床知识**：被测系统无需提前读取或受限于 `phase_taxonomy.json` 枚举词表，可自由接入医学教材、外科手术指南、知识库 RAG、多轮反思或自定义 Agent 流水线。

#### 参考安全读取示例（Python）

你可以直接复用 `benchmark/tools/run_baseline.py` 中已实现的白名单加载器 `load_sanitized_case_inputs`：

```python
import sys
from pathlib import Path

sys.path.insert(0, "benchmark/tools")
from run_baseline import load_sanitized_case_inputs

procedure_name_zh, frames_by_vid = load_sanitized_case_inputs(
    Path("benchmark/gt_formatted/case_255"),
    target_videos=["VID004"],
    provide_procedure_name=True,
)
# procedure_name_zh -> "腹腔镜胆囊切除术"
# frames_by_vid["VID004"][0] 仅含 7 个白名单字段：
# {"video_id": "VID004", "sample_idx": 0, "image_path": "frames_5hz/VID004/000000.jpg", ...}
```

---

### 2.2 被测系统输出格式规范（`pred_case.json` Output Contract）

被测系统须输出单一 UTF-8 JSON 文件 `pred_case.json`。模型**不需要输出固定阶段枚举码**，只需按视频分片局部秒数输出自由中文阶段名与临床操作描述。

#### 标准输出示例

```json
{
  "schema_version": "1.0.0",
  "case_id": "case_255",
  "model_name": "my-surgical-vlm-v1",
  "target_videos": ["VID004"],
  "phases": [
    {
      "video_id": "VID004",
      "start_sec": 0.0,
      "end_sec": 255.0,
      "phase_name_zh": "游离并夹闭离断胆囊动脉",
      "description_zh": "使用单极电钩游离显露胆囊动脉，施夹器于远近端施夹后用腔镜剪刀剪断离断。"
    },
    {
      "video_id": "VID004",
      "start_sec": 255.0,
      "end_sec": 288.0,
      "phase_name_zh": "裸化辨认胆囊管",
      "description_zh": "进一步解剖胆囊三角，裸化胆囊管并确认其与胆总管汇入关系，预置夹闭，暂未剪断。"
    }
  ],
  "key_events": [],
  "run_metadata": {
    "input_mode": "frames_5hz",
    "prompt_tokens": 120000,
    "completion_tokens": 8500,
    "wall_time_sec": 58.2,
    "estimated_cost_usd": 0.42
  }
}
```

#### 顶层字段说明

| 字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `schema_version` | 推荐 | `string` | 契约版本号，固定建议 `"1.0.0"` |
| `case_id` | 必填 | `string` | 病例标识，必须与 `--case` 一致（如 `"case_255"`） |
| `model_name` | 必填 | `string` | 被测系统/模型名称，将展示在最终评测报告中 |
| `target_videos` | 推荐 | `string[]` | 声明本次推理覆盖的分片子集（如 `["VID004"]`）。若省略或为空列表，默认评测整例全部视频分片 |
| `phases` | 必填 | `object[]` | 预测的手术阶段区间列表，区间采用半开区间约定 `[start_sec, end_sec)` |
| `key_events` | 可选 | `object[]` | 关键时间点事件列表，无预测可传 `[]` |
| `run_metadata` | 可选 | `object` | 工程运行信息（`wall_time_sec`、`estimated_cost_usd` 等），仅作诊断记录，不参与打分 |

#### `phases[]` 单条阶段字段说明

| 字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `video_id` | 必填 | `string` | 所属分片编号，如 `"VID004"`（必须匹配该病例视频列表） |
| `start_sec` | 必填 | `number` | **分片内从 `0.0` 起算**的起始秒数，须满足 `0 <= start_sec < end_sec` |
| `end_sec` | 必填 | `number` | **分片内局部结束秒数**（不超过对应视频时长） |
| `phase_name_zh` | 必填 | `string` | 非空自由中文阶段名称（无词表限制） |
| `description_zh` | 必填 | `string` | 非空自由中文临床描述，建议写明步骤意图、关键解剖结构、使用器械及主要动作/因果顺序 |
| `standard_phase_code` | 可选 | `string` | 若模型自有合法 `phase_taxonomy.json` 标准码且每段均有有效值，评测器直接采用；否则自动由内部标准化映射器归类 |

#### `key_events[]` 单条事件字段说明（可选）

| 字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `video_id` | 必填 | `string` | 所属分片编号 |
| `sec` | 必填 | `number` | 分片内事件发生时刻（局部秒数） |
| `event_type_zh` | 必填 | `string` | 建议枚举：`出血`、`止血`、`夹闭/切断`、`取标本`、`镜头拔出体外` |
| `description_zh` | 可选 | `string` | 事件补充描述 |

---

### 2.3 CholecT50 模式输出格式规范（`phases[]` + `actions[]`）

在 `--case cholect50` 下，被测系统应在保留 `phases[]` 宏观阶段的同时，平级输出细微动作数组 **`actions[]`**。`actions[]` 明确支持以下两种结构化契约（**不接受未拆字段的自然语言整句**）：

1. **模式 1（`numeric` 数字 ID 路径，0 LLM 直评）**：每条动作提供 `triplet_id`（`0–99`，`-1` 表示无操作），或提供 `instrument_id`（`0–5`）、`verb_id`（`0–9`）、`target_id`（`0–14`）；
2. **模式 2（`text` 结构化三字段路径，先转数字再评）**：每条动作必须明确拆出 **`instrument`、`verb`、`target`** 三个非空字符串字段（支持任意中英文外科表述，门禁内直接丢弃未拆分的长句）。

#### CholecT50 `pred_case.json` 标准示例（同时兼容 `phases[]` 数字 `phase_id` 零 LLM 跳过归类）

```json
{
  "schema_version": "1.1.0",
  "benchmark_mode": "cholect50",
  "case_id": "cholect50",
  "model_name": "my-cholect-agent",
  "target_videos": ["VID12"],
  "phases": [
    {
      "video_id": "VID12",
      "start_sec": 0.0,
      "end_sec": 128.0,
      "phase_id": 0,
      "phase_name_zh": "术野准备与粘连显露",
      "description_zh": "建立术野并轻度分离胆囊周围粘连，准备进入胆囊三角。"
    }
  ],
  "actions": [
    {
      "video_id": "VID12",
      "start_sec": 12.0,
      "end_sec": 45.0,
      "triplet_id": 7,
      "confidence": 0.92
    },
    {
      "video_id": "VID12",
      "start_sec": 35.0,
      "end_sec": 42.0,
      "instrument": "双极电凝",
      "verb": "电凝",
      "target": "肝脏"
    }
  ]
}
```

#### `actions[]` 单条字段说明

| 字段 | 适用模式 | 必填要求 | 类型 | 说明 |
|---|---|---|---|---|
| `video_id` | 通用 | 必填 | `string` | 视频编号（如 `"VID12"`） |
| `start_sec` / `end_sec` | 通用 | 与 `sec` 二选一 | `number` | 动作持续区间 `[start_sec, end_sec)`（**允许同秒多器械并发重叠，门禁绝不裁剪**） |
| `sec` | 通用 | 与起止区间二选一 | `number` | 逐秒输出简写，门禁自动展开为 `[floor(sec), floor(sec) + 1.0)` |
| `triplet_id` | 模式 1 (`numeric`) | 与三整数 ID 二选一 | `int` | CholecT50 标准三元组编号 `0–99`（`-1` 表空动作；`0–93` 计入有效操作主指标） |
| `instrument_id` / `verb_id` / `target_id` | 模式 1 (`numeric`) | 未传 `triplet_id` 时全必填 | `int` | 器械 `0–5`、动词 `0–9`、目标 `0–14`（允许 `-1` 表缺项） |
| `instrument` / `verb` / `target` | 模式 2 (`text`) | 模式 2 下三者全必填 | `string` | 结构化拆分的器械、动词、解剖目标（支持中英文） |
| `confidence` | 通用 | 可选 | `number` | `[0, 1]` 置信度；省略默认 `1.0`，提供时额外计算对齐学术界的 `mAP_IVT` |

> [!TIP]
> 在 `cholect50` 模式下，若 `phases[]` 每段也带上了合法的 CholecT50 数字 `phase_id`（`0–6`）或 `standard_phase_code`（`C50_P0_preparation`–`C50_P6_gallbladder_extraction`），评测器同样自动跳过阶段归类 LLM 调用，结合 `--action-mode numeric` 可实现 **0 API 调用、约 1 秒内出全套报告**。

---

## 三、测评方法与评测报告解读

### 3.1 算分前合法性门禁（Validity Gate）

评测器 `evaluate.py` 在计算任何分数之前，先对 `phases[]` 执行严格、无偏的清洗（见 `normalize_predictions`）：

1. **无效段剔除**：丢弃时间倒挂（`start_sec >= end_sec`）、非有限数值、区间全落在视频时长外、以及 `phase_name_zh` 与 `description_zh` 同时为空的记录，并统计入 `invalid_segments_dropped`。
2. **越界截断与重叠裁剪**：将 `[start_sec, end_sec)` 钳位至 `[0, duration_sec]`；按起始时间排序后，若相邻预测区间重叠，自动把前一段终点裁剪至后一段起点（若被完全吞并则弹出），保证同一时刻至多存在 1 个预测标签，冲突数计入 `overlap_trimmed_count`。
3. **未标注尾帧豁免**：人类专家标注精确到整秒，视频末尾 `<1s` 的未标注尾帧（`is_annotated == false`）自动跳过不参评。
4. **空白区记为 `UNLABELED`**：参评有效帧上未被任何合法预测覆盖的时段标记为 `UNLABELED`，直接在时序和临床覆盖率中自然折损得分，不做额外重复扣分。

---

### 3.2 模块一：时序分割分 `temporal_score`（0–100，权重 0.4）

时序模块先将自由文本阶段映射为统一标准标签，再以 **纯确定性 Python 算法** 在参评的 5 Hz 帧序列上算分：

1. **评测器内部阶段归类**：若预测未给出合法 `standard_phase_code`，评测器调用 Judge 将每段 `phase_name_zh` + `description_zh` 映射到 `schemas/phase_taxonomy.json` 的 8 个标准阶段大类（`P1_port_placement` 至 `P8_final_inspection_closure`），仅纯无关文本映射为 `OTHER`（映射器明确区分「未发生实质离断的三角解剖 `P3`」与「夹闭/凝闭实质离断 `P4`」）。
2. **三项确定性核心指标**：
   - **`Relaxed Macro-F1@±5s`（权重 0.5）**：在相邻 GT 阶段切换时刻前后 **±5 秒** 缓冲带内，只要预测标签匹配切换前或切换后的任一 GT 阶段即判命中（`UNLABELED` 与 `OTHER` 不享受容差）；随后对本评测范围出现的每个标准类别分别算 F1 取宏平均。
   - **`Segmental F1@25`（权重 0.3）**：将连续相同标签的 5 Hz 帧合并为离散区间（跳过 `UNLABELED`），按同视频同类别做贪心最大时间交并比匹配，仅当 $\text{tIoU} \ge 0.25$ 计为真阳性（TP），多余的频繁跳变短碎片计为假阳性（FP）。该指标专门惩罚反复震荡的过切噪声。
   - **`EditScore`（权重 0.2）**：将每段视频逐帧标签序列相邻去重压缩为转移序列 $A$ 与 GT 转移序列 $B$，计算归一化 Levenshtein 编辑得分 $1 - \frac{\text{Levenshtein}(A, B)}{\max(|A|, |B|)}$，按各视频 GT 转移长度加权汇总。

$$S_{\text{temporal}} = 100 \times \left(0.5 \cdot \text{Macro-F1}_{\pm 5\text{s}} + 0.3 \cdot \text{Segmental F1@25} + 0.2 \cdot \text{EditScore}\right)$$

---

### 3.3 模块二：临床内容分 `clinical_score`（0–100，权重 0.6）

临床内容评测严格实行**「Judge 只判离散档位，Python 做全部精确算术」**：

1. **多对一时间交集聚合与覆盖系数 $c_k$**：
   对第 $k$ 个 GT 阶段 $G_k = [a_k, b_k)$，筛选出同视频分片内满足以下任一条件的有效重叠预测段集合 $P(G_k)$（避免邻近阶段 `1s` 边界漂移误入触发幻觉）：
   $$P(G_k) = \left\{ p \;\middle|\; |p \cap G_k| \ge 2.0\text{s} \;\lor\; \frac{|p \cap G_k|}{|p|} \ge 0.30 \right\}$$
   覆盖率 $c_k = \min\left(1,\; \frac{\sum_{p \in P(G_k)} |p \cap G_k|}{b_k - a_k}\right)$（由于门禁已保证预测段两两不重叠，交集时长可直接求和）。若 $P(G_k)$ 为空或 $c_k = 0$，直接得 `0` 分。

2. **关系绑定四槽位核查均值 $R_k$**：
   Judge（`temperature=0`）对照 `gt_eval_rubric.json` 逐条核查以下四个槽位，每条只能输出 `1.0 / 0.5 / 0.0`（当细则 `partial_0_5` 为 `null` 时禁给 `0.5`）：
   - `step_intent`（子步骤意图）
   - `anatomy`（解剖目标）
   - `instruments`（器械与耗材）
   - `actions_findings`（核心动作与现象）

   > [!IMPORTANT]
   > **强制关系绑定原则**：`anatomy` 与 `instruments` 严禁孤立词面凑词得分——只有当该解剖结构或器械在预测中绑定了正确的动作主体、器械–目标配对、因果先后顺序与结果极性时才可得分；张冠李戴、主谓宾颠倒或极性反转一律判 `0.0`。

   Python 对该阶段全部 $N_k$ 个非空核查项取等权均值：$R_k = \frac{1}{N_k}\sum_{i=1}^{N_k} s_i$。

3. **阶段整体语义自洽系数 $\alpha_k \in \{1.0, 0.5, 0.0\}$**：
   Judge 结合专家参考与该时段按时间排列的所有预测文本，判定整段句意与时序逻辑自洽度：
   - **`1.0`（语义完全自洽）**：主谓宾配对、不可逆动作先后因果顺序（如先暴露/施夹再剪断）与结果极性完全准确，各子段无自相矛盾；
   - **`0.5`（局部自洽但掺杂混乱）**：部分子段核心逻辑正确，但同一 GT 时段内混入了前后矛盾、顺序错乱或明显荒谬的其他子段描述；
   - **`0.0`（核心句意错误/颠倒 — 一票否决）**：主谓宾角色颠倒、因果反转（如先剪断血管再施夹）、否定/完成极性反转或完全违背外科逻辑，直接将该阶段临床分归零。

4. **三类临床幻觉红线扣分（$H_k$）**：
   Judge 结合通用临床红线定义与阶段高危陷阱逐一判定是否触发（`true / false`）：
   - `H1 (anatomical_confusion)`：把主要操作目标错认成其他冲突器官/血管/管道；
   - `H2 (action_instrument_fabrication)`：捏造未发生的不可逆操作（施夹、离断、缝合、装袋等）或看错关键主器械；
   - `H3 (complication_fabrication)`：无出血/胆漏时段捏造突发大出血抢救，或明显出血止血时段反称术野洁净无血。

   每触发 1 条红线扣除该阶段得分的 **30%**（最低扣至 0）。

5. **单阶段与全病例汇总公式**：
   $$S_{\text{content}, k} = c_k \cdot \alpha_k \cdot R_k \cdot \max(0,\; 1 - 0.3 \cdot H_k) \in [0, 1]$$
   $$S_{\text{clinical}} = \frac{100}{M} \sum_{k=1}^{M} S_{\text{content}, k}$$
   全病例按 $M$ 个 GT 阶段条数等权平均（避免超长常规游离阶段掩盖短时高危离断/止血步骤）。

---

### 3.4 关键事件点检出与综合总分

- **关键事件指标 `key_event_metrics`（可选）**：仅当 GT 的 `key_events` 非空时启用，按同视频同事件类别做时间差绝对值最小化一对一匹配，输出 `Point-F1@±5s` 与 `Point-F1@±10s`；若病例 GT 未单独标注关键事件（如 `case_255`），该字段为 `null`。
- **综合总分**：
  $$S_{\text{overall}} = 0.4 \cdot S_{\text{temporal}} + 0.6 \cdot S_{\text{clinical}}$$
  所有报告均强制并列输出 `overall_score`、`temporal_score` 与 `clinical_score`。

---

### 3.5 评测报告解读与常见低分排查表

评测输出包含两份核心文件：
- **`eval_summary.md`**：一目了然展示综合/分项总分、`slot_scores`（已按 $c_k \cdot \alpha_k$ 折算）、`mean_coherence_alpha_k`、`hallucination_rate` 与逐阶段得分表；
- **`eval_report.json`**：完整结构化报告，可在 `per_phase_details[]` 中查看每阶段的 `coherence_reason`、每条 `item_id` 的具体 `evidence` 及每条触发幻觉的冲突原文。

| 典型低分现象 | 报告中的信号 | 常见原因与改进建议 |
|---|---|---|
| `Segmental F1@25` 与 `EditScore` 极低（例如 `< 0.2`） | `normalized_predicted_phases` 数量远多于 GT 阶段数，短阶段反复横跳 | 滑动窗口之间缺乏全局状态平滑，同一操作被反复切碎；建议增加跨窗口事件平滑与宏观阶段边界合并 |
| `unlabeled_ratio > 0`、`mean_coverage_c_k` 偏低 | 时序与内容分同步按比例下降 | 视频存在空白时段未被任何 `phases[]` 覆盖；检查分片局部起止时间是否连续覆盖 `[0, duration_sec]` |
| `R_k` 低但文本提到了关键词 | `item_results` 中 `anatomy`/`instruments` 得 `0.0` | 触发关系绑定扣分（虽写出器械或器官名，但作用对象或步骤绑定错误） |
| `R_k > 0` 但 `phase_content_score == 0.0` | `coherence_alpha_k == 0.0`（或 `0.5`）且伴随 `H1`/`H2` | 该阶段时段内前后子段自相矛盾、不可逆操作因果顺序颠倒或把游离阶段误标成离断/装袋；需重点检查该阶段 `coherence_reason` |

---

### 3.6 CholecT50 模式评测指标与四维报告解读

与 `clinical` 模式的 `S_clinical`（LLM 核查）不同，CholecT50 模式保留 `S_temporal`（占 40%）评价 `phases[]`，将中间 60% 权重替换为纯确定性 **`S_action`（细微动作三元组分）**，并在顶层并列汇报 **四大核心分数**：

1. **时序分割分 `temporal_score`（0–100，权重 0.4）**：基于 CholecT50 7 阶段词表在 `1 Hz` 帧上计算 `Macro-F1@±5s (0.5) + Segmental F1@25 (0.3) + EditScore (0.2)`，同步汇报 `phase_macro_jaccard`（mIoU）与 `strict_frame_acc`。
2. **细微动作分 `action_score`（0–100，权重 0.6）**：聚焦 `0–93` 有效操作三元组集合（过滤 `94–99` 静止无目标态以防空操作刷分），采用 **「输入适配 + 纯 Python 确定性核心算分」** 架构：
   - **模式 2（`text`）前置转换**：内置中英同义词词典 O(1) 匹配 + 未命中独特词条去重批量缓存 LLM 映射，统一绑定 `triplet_id` 并落盘可审计的 **`converted_pred_case.json`**（若使用 `--action-mode numeric` 则完全 0 LLM）；
   - **核心算分 `action_score_raw`**：`100 × (0.5 · Macro-F1_IVT + 0.3 · Action-Seg-F1@25 + 0.2 · Mean F1_I,V,T)`，同步输出六维解耦 `I / V / T / IV / IT / IVT`、传统口径 `gt_present_macro_f1_ivt`、`micro_f1_ivt` 及可选 `mAP`；
   - **单轨缺项保护**：若 `actions[]` 省略或为空，记 `action_score = 0.0`、`hallucination_score = null`（不误赋高安全分）。
3. **防幻觉安全分 `hallucination_score`（0–100，0 LLM 确定性检测）**：利用 `1 Hz` 数字真值计算三类临床高危幻觉：
   - **`H_C1`（`h_c1_anat_combo`）**：拼出 100 类外非法组合（`invalid_combo`）或把胆囊动脉与胆囊管互换混淆；
   - **`H_C2`（`h_c2_irrev_fab`）**：在 GT 前后 `±5s` 无对应动词时捏造不可逆关键动作（`clip=4`, `cut=5`, `pack=8`）；
   - **`H_C3`（`h_c3_empty_frame`）**：在 GT 纯黑隐私/无器械空帧上无中生有预测有效操作；
   - 合成综合高危幻觉率 $H_{\text{rate}} = 0.35 h_{C1} + 0.45 h_{C2} + 0.20 h_{C3}$ 后，输出 **`hallucination_score = 100 × (1 - H_rate)`**，并按**方式 A**以乘子 $p_{\text{hal}} = \max(0, 1 - \lambda \cdot H_{\text{rate}})$（默认 $\lambda = 0.5$）计算最终 `action_score = action_score_raw × p_hal`。
4. **综合总分 `overall_score`**：`0.4 × temporal_score + 0.6 × action_score`（多台视频按每台独立计算后输出 `mean ± std` 及逐视频明细）。

在可视化看板 `eval_scores.png` 中，CholecT50 模式会自动切换为 **四卡顶部总览 + 六维解耦条形图 + 幻觉门控警示条 + 7 阶段时序色带 + Top-15 三元组 / 逐视频排行榜**，完整设计与公式推导见 [CHOLECT50_DESIGN.md](./CHOLECT50_DESIGN.md)。
