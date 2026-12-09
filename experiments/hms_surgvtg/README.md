# 完整视频标注、prompt 与评测实验

本目录保存 2026-12-08 / 2026-12-09 实验中实际使用的代码与 prompt。它是实验代码快照，运行依赖下述外部输入，不包含视频、图像、数据集答案、API 凭据或原始 API 日志。`source_manifest.json` 记录来源文件与整理前后的 SHA-256。

本次整理调整项目 / 数据路径、ffmpeg 路径与环境变量配置读取，并补充协议记录中 Astra 的实际拼图布局。实际 prompt、事件判据、预测归一化与评分逻辑未改动。模型名是实验使用的网关别名，当前可用性取决于使用者的服务账号。

## 文件对应关系

| 目录 | 内容 |
|---|---|
| `prompt_design/` | Claude 设计与修订脚本、初稿 / Claude 修订稿 / 最终 prompt，以及人工复核修正脚本 |
| `argon/` | Gemini 完整 MP4 输入、按病例并发、结果校验与续跑、HMS 查询区间指标和测试 |
| `astra_opus/` | Astra / Opus 整时间轴拼图输入、视觉接口探测、校验、预测转换和评测 |
| `rescore/` | 将已完成 Gemini 预测转换为现有 benchmark 数值格式，再评分和核验 |

通用评测代码与标签规范位于 [benchmark](../../benchmark)，详见 [使用指南](../../benchmark/USAGE.md)。

## 冻结的实验协议

- CholecT50：35 个训练视频、5 个验证视频、10 个测试视频；本轮标注和评测使用后两部分，共 15 个视频。
- Claude prompt 设计只使用训练集的 `VID13`、`VID43`、`VID70`、`VID35`、`VID79`，合计 240 张带时间戳的抽样帧和 296 条发布答案。Claude 没有连续观看这五条完整视频。
- 推理收到视频特定的 phase / instrument / triplet 查询名，共 808 条查询。这是**带查询条件的时序定位**；与只给视频、要求穷举所有事件的标注任务存在输入差异。
- 每条视频按 phase → instrument → triplet 顺序处理；子层使用同一模型上一层的预测区间。推理输入不包含 GT 区间或 GT 父范围。
- Gemini 每层收到一条完整 MP4，保留原始 1 FPS 全时间轴；不同病例可并发，同一病例三个层级依次执行。没有把时间轴切成多个推理窗口。
- Opus 使用按时间排序的 4×4 拼图；Astra 超过 50 张图时采用 20×4 拼图。每个源帧只出现一次，单帧显示尺寸保持 512×288，标签位于画面外。拼图只是空间打包。
- Gemini 视频宽度上限 640 像素；Astra / Opus 的媒体格式、拼图布局和传输接口不同。这些结果不能解释为完全相同输入下仅更换模型的对照。
- 选择首次完整且通过结构校验的回复；只允许格式重试，不按 GT 得分选择回复。不完整任务不能作为全量评测结果发布。

### 时间边界与两个评测口径

Prompt 输出整数秒**闭区间** `[s,e]`，N 帧的合法时间戳为 `0..N-1`。先合并连续段，再裁剪至模型自己的父预测范围，最后保留 `e-s>=3` 的段，即至少四个标注帧。不同 phase 不可共用端点，instrument / triplet 查询之间允许重叠。四帧过滤是本实验明确冻结的复现约定，不声称已核验论文未开源的实现。

`argon/evaluate.py` 的主指标按端点差计算 temporal-union IoU，另报闭区间 frame-union 诊断值。`rescore/adapt_predictions.py` 为保持既有重评分协议，**保留端点数值，不做 `end+1`**；通用 benchmark 按 `[s,e)` 解释。这是需要披露的边界口径差异，不能把它写成无损的闭区间语义转换。转换检查保证的是所有原始端点数值保持一致。

## 环境与路径

从仓库根目录执行：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-experiments.txt
cp .env.example .env

export SURGICAL_PROJECT_ROOT="$PWD"
export CHOLECT50_ROOT=/path/to/CholecT50
# 可选：ffmpeg / ffprobe 不在 PATH 时指定绝对路径。
export FFMPEG=ffmpeg
export FFPROBE=ffprobe
```

在本地 `.env` 填写 `XHUB_API_KEY`，也可通过同名环境变量提供；环境变量优先。不需要凭据即可运行离线指标测试或数值模式评测。原实验传输适配针对 `api3.xhub.chat`；不要仅修改模型名就假定其他服务具有相同的原生视频、Messages、Responses 或流式响应能力。

`CHOLECT50_ROOT/videos/VIDxx/000000.png` 应保留原始 1 Hz 帧及连续编号。项目已有数据导入工具，具体参数见 [benchmark 使用指南](../../benchmark/USAGE.md)。

实验脚本默认将数据与运行记录写在自身所在目录。**先把需要的脚本复制到被 Git 忽略的运行目录，再运行。** `SURGICAL_PROJECT_ROOT` 显式指定仓库位置后，运行目录可以放在其他磁盘。

## Gemini 完整视频标注

先准备下列外部文件：

| 文件 | 内容与用途 |
|---|---|
| `queries.json` | 推理查询数组；每行只能有 `id, video, level, query, parent_id, duration_sec, split` 七个字段；不得包含 `segments` 等答案字段 |
| `gt/val.jsonl`, `gt/test.jsonl` | 与查询 ID 对应的发布答案，仅供独立评测器读取 |
| `protocol.json` | 本次实验的数据来源、版本、划分、查询生成与评分约定，用于报告追溯 |

查询中的 `id` 和 `parent_id` 保持发布数据的层级关系；`duration_sec` 等于该视频原始 1 FPS 帧数。不要把医生临床阶段表或 5 Hz 原子事件格式直接当成 HMS 查询文件。当前 HMS 评测脚本固定检查 808 条查询，是这次 15 视频实验的入口，不是任意子集评测器。

```bash
RUN=benchmark/outputs/my_argon_run
mkdir -p "$RUN"
cp experiments/hms_surgvtg/argon/*.py "$RUN/"
cp experiments/hms_surgvtg/argon/system_prompt.txt "$RUN/"
# 将上述外部输入文件放入 RUN，数据不会由这些命令生成。
.venv/bin/python "$RUN/run_annotation.py" --out "$RUN" --workers 3
```

全量标注成功后脚本自动调用同目录的 `evaluate.py`，因此运行前应准备评测输入；推理函数本身只读 `queries.json`、prompt 和视频。重复使用同一目录会复用已完成层级；更换模型、prompt、查询或输入协议时使用新目录。

## 对已有预测按当前 benchmark 重评分

不需要再次调用标注 API。输入目录须包含 `all_predictions.json`、`queries.json` 和 HMS `eval_report.json`；转换器会核对报告中的预测哈希、查询词表、划分和端点往返一致性。

```bash
SOURCE=benchmark/outputs/my_argon_run
DEST=benchmark/outputs/my_rescore
.venv/bin/python experiments/hms_surgvtg/rescore/adapt_predictions.py \
  --source "$SOURCE" \
  --spec benchmark/schemas/cholect50_spec.json \
  --out "$DEST"

# 先按 benchmark/USAGE.md 准备 CholecT50 的格式化 GT。
.venv/bin/python benchmark/tools/evaluate.py \
  --case cholect50 --pred "$DEST/pred_case.json" \
  --out-dir "$DEST/test" --split test \
  --mode cholect50 --action-mode numeric --hallucination-lambda 0.5
```

使用 `--split val` 或 `--split val_test` 可评测另外两个范围。输出包括 `eval_report.json`、`eval_summary.md` 和 `eval_scores.png`。数字阶段 / 三元组 ID 输入可直接评分，不需要 LLM judge。独立 instrument 层被保存在辅助文件中；通用 benchmark 的 I/V/T 分数由三元组动作推导。

`rescore/run_rescore.py` 还保存了原实验更严格的检查流程，依赖实际测试生成的 `preflight.json`、`snapshot_source_sha256.json`、`evaluator_source_sha256.json` 等文件；没有这些文件时请用上面的通用转换与评测命令，不要伪造检查记录。

## Astra / Opus 对照代码

把 `astra_opus/` 下的 Python 文件和 `system_prompt.txt` 复制到独立运行目录，并准备与 Gemini 完全一致的 `queries.json`。设置 `GEMINI_RUN` 指向已完成的 Gemini 目录。匹配评测还需要从同一评分快照保存 `expected_benchmark_sha256.json` 和 `expected_gt_sha256.json`；评测前后均会核验，不能混用不同评分器或 GT。

在运行目录完成准备后，依次执行（路径替换为实际运行目录）：

```bash
export GEMINI_RUN="$SURGICAL_PROJECT_ROOT/benchmark/outputs/my_argon_run"
RUN=benchmark/outputs/my_astra_opus_run
.venv/bin/python "$RUN/workflow.py" protocol
.venv/bin/python "$RUN/workflow.py" prepare --workers 3
.venv/bin/python "$RUN/prepare_astra.py"
.venv/bin/python "$RUN/workflow.py" probe --model astra
.venv/bin/python "$RUN/workflow.py" probe --model opus
.venv/bin/python "$RUN/workflow.py" run --model astra --workers 3
.venv/bin/python "$RUN/workflow.py" run --model opus --workers 3
```

`probe` 和 `run` 会调用付费 API；`prepare` 只生成本地图像。这里提供的是执行代码，不以代码存在或任务启动证明模型评测已经完成。`evaluate_new.py` 的历史 Gemini 对照报告路径默认指向 `benchmark/outputs/cholect50_rescore_20261209_v1`；复用其他实验时需显式对齐该对照路径与评分快照。

## Prompt 设计与后续修正

直接标注请使用 `system_prompt.txt` 最终版，其 SHA-256 为 `56631fe89b7b9733f20f4a2a54f21e05f47d8c46d9a52c85c1cf8618a6739bb9`。三处运行入口中的最终 prompt 内容相同。

如需重新设计，`write_prompt_with_claude.py --workdir <目录>` 需要训练集 `claude_context.json`；修订脚本还需要 `training_instrument_semantics_audit.json` 和初稿包。它们不是仅凭这份代码就会自动下载的文件。将脚本复制到设计目录后运行；不要将验证 / 测试答案放进设计上下文。

`system_prompt.initial.txt` 与 `system_prompt.claude_revision.txt` 用于追溯，`finalize_prompt.py` 保存后续修正：器械可见与三元组动作分开；Calot 解剖名称；七阶段定义；闭区间端点；模糊帧利用前后证据；先合并、再裁剪、最后过滤。最终修正脚本读取 `claude_prompt_revision.raw.json` 和训练上下文，适用于原始修订包，不能假定对任意新草稿的字符串替换都有效。

## 离线验证

```bash
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m unittest discover -s benchmark/tests -v
.venv/bin/python -m unittest discover -s experiments/hms_surgvtg/argon -p 'test_*.py' -v
```

这些测试核查代码和指标行为，不调用真实标注模型，不构成新的视频标注结果。

相关文档：[Benchmark USAGE](../../benchmark/USAGE.md)、[CholecT50 评分设计](../../benchmark/CHOLECT50_DESIGN.md)。
