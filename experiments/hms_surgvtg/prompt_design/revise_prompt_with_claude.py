#!/usr/bin/env python3
import json
from pathlib import Path
import shutil
import write_prompt_with_claude as workflow

OUT = Path(__file__).resolve().parent
audit = json.loads((OUT / 'training_instrument_semantics_audit.json').read_text())
draft = {name:(OUT/name).read_text() for name in ['system_prompt.txt','user_template.txt','design_notes.txt']}

instruction = '''请修订你刚基于五个训练病例写出的 Gemini prompt。只做 prompt 设计，
不要执行标注。下述审计只使用同样的五个 TRAIN 视频，未查看评测答案。

必须纠正以下问题：
1. 器械层语义：对五例全部78条 instrument 查询，将原始逐帧标签中出现的器械类别
按 phase 限定、聚合连续帧，再保留 end-start>=3 的段，可以100%精确重建发布答案。
其中431个器械阳性秒仅有 null_verb/null_target 三元组。故该 benchmark 的 instrument
层对应可识别器械的出现/存在，不要求同时夹持组织、发生运动或执行具体动作。
删除初稿“边缘静置、未接触组织、正在进出场一律不算”的规则，删除末尾“器械可见
不能算在用”自检。器械能被可靠识别时，不应因未发生 triplet 动作排除；只有杆、
阴影或反光而无法判断类别时仍不能猜测。与 triplet 三者同时成立清楚区分。
2. Phase 在源数据里是每帧唯一标签，不同 phase 查询不能在同一秒互相重叠；
instrument/triplet 不同查询可以重叠。不强迫全部7阶段都出现，不强迫固定顺序。
“不强制填满”不能被写成禁止完整覆盖。有连续上下文支持时，应覆盖真实持续阶段；
短暂器械切换、镜头变化或非主导的止血动作不自动构成阶段变化。可用简短定义说明
7个官方 phase 名称（保留 carlot-triangle-dissection 的原拼写）。
3. 不把看不清机械等同于事件不存在。尤其数据中的全黑图可能是出体画面脱敏：
不自动把它视为新阶段或强制结束原阶段。阶段判断可以利用前后连续的手术上下文；
器械/动作则不得从黑帧、术式常规或预期流程臆造。若连续性确有充分视觉支持可延续，
无法判断时留空；不要桥接已经确认事件不存在的帧。真实的间隙必须保留。
4. 不使用“持续久就是牵拉，持续短就是接触”的时长捷径。grasp/retract 看夹持、
组织张力/位移及维持关系。coagulate 必须结合当下器械行为与新出现的动态组织反应；
已有焦痂、既有烟雾、单次反光/闪光或单纯接触不能单独证明当前凝固。clip 不能由
已有夹推断。pack 指目标组织/标本正在被装入袋内，单独抓袋、提袋或整理袋口不足以
证明 pack。允许结合前后帧和跨时间的清晰解剖连续性辨认目标，不只看单个模糊帧；
仍不能仅由器械身份或预期手术顺序推断目标。
5. 保留原输出 schema、整数秒闭区间、父预测范围、空父则空子、至少4个连续帧的
草案过滤约定。这里的四帧过滤是我们明确冻结的复现约定，不声称已核验未开源代码。
先区分持续事件与真实空档并规范化连续段，再在父范围内裁剪并按四帧规则过滤。
不应把同一连续事件拆成几个不足四帧的碎段后误删；不能把不同父段间的真实空档连接。

返回一份完整、可以直接给 Gemini 的中文 prompt 包，不只给修改说明。
system_prompt 约2200-3000中文字符；user_template 与之完全一致；design_notes 简短。
只返回一个有效 JSON 对象，键为 system_prompt（字符串）、user_template（字符串）、
design_notes（字符串数组）、completion_marker（固定为 <END_REVISED_PROMPT>）。
所有内容字段非空。不要把训练病例编号、具体答案、审计计数或本次修改历史写入
system_prompt。审计结果可简要放 design_notes。不要输出 Markdown 围栏。
'''
content = [{'type':'text','text':instruction + '\nTRAIN-ONLY AUDIT:\n' + json.dumps(audit,ensure_ascii=False) + '\nINITIAL PROMPT PACKAGE:\n' + json.dumps(draft,ensure_ascii=False)}]
reply = workflow.call_claude(OUT, 'prompt_revision', content, '<END_REVISED_PROMPT>', max_tokens=16000)
parsed = json.loads(reply.strip().removeprefix('```json').removesuffix('```').strip())
for key, name in [('system_prompt','system_prompt.txt'),('user_template','user_template.txt'),('design_notes','design_notes.txt')]:
    val = parsed.get(key)
    if isinstance(val,list):
        val = '\n'.join('- '+str(x) for x in val)
    if not isinstance(val,str) or not val.strip():
        raise RuntimeError('Missing non-empty '+key)
    initial = OUT/(Path(name).stem+'.initial.txt')
    if not initial.exists():
        shutil.copy2(OUT/name,initial)
    (OUT/name).write_text(val.strip()+'\n',encoding='utf-8')
status = json.loads((OUT/'status.json').read_text())
status.update(status='revised_prompt_ready_for_user_review', revision='Claude revised using training-label semantics audit',
              instrument_queries_audited=78,exact_instrument_reconstruction_matches=78,
              gemini_annotation_started=False,evaluation_started=False)
workflow.save_json(OUT/'status.json',status)
print(json.dumps({'event':'revised_prompt_ready','directory':str(OUT)}),flush=True)
