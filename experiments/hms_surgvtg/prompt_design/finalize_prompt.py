import json
from pathlib import Path

root = Path(__file__).resolve().parent
draft = json.loads((root / 'claude_prompt_revision.raw.json').read_text())
system = draft['system_prompt']
template = draft['user_template']

system = system.replace(
    '不同phase查询的区间不得在同一秒互相重叠，首尾相接是允许的。',
    '不同phase查询的区间不得在同一秒互相重叠。相邻阶段可以无空档衔接，但闭区间不得共享端点：前段末秒为e时，后段最早从e+1开始。'
)
system = system.replace(
    '指颈动脉三角区的分离解剖阶段。',
    '指胆囊三角（Calot三角）区域的分离解剖阶段。'
)
definitions = '''
七个阶段的语义参考如下；它们描述持续的主导手术目的，不由单个短动作决定：
- preparation：建立或调整初始术野、暴露和操作条件。
- carlot-triangle-dissection：分离胆囊三角区域，暴露并辨认胆囊管、胆囊动脉等结构。
- clipping-and-cutting：以夹闭并切断已辨认的胆囊管、胆囊动脉等结构为主。
- gallbladder-dissection：将胆囊从肝床逐步分离。
- gallbladder-packaging：将游离胆囊装入取物袋及相关装袋准备。
- cleaning-and-coagulation：以清理术野、吸引冲洗、检查或处理出血为主。
- gallbladder-extraction：将胆囊标本或装有标本的取物袋经切口取出。
'''
system = system.replace('\n\n四、instrument语义', '\n' + definitions + '\n四、instrument语义')
system = system.replace(
    '单帧模糊而无法判断时，以不成立为保守选择。',
    '结合前后连续视觉证据仍无法确认目标时，该triplet不成立。'
)
system = system.replace(
    '1. 先在完整作用域内识别持续事件、区分真实空档，把同一连续事件合并为一个连续段，不得把同一事件切成零碎小段。',
    '1. 先依据完整视频识别持续事件、区分真实空档，把同一连续事件合并为一个连续段，不得把同一事件切成零碎小段。'
)
system = system.replace(
    '不同查询之间允许重叠。',
    '不同instrument查询之间、不同triplet查询之间允许重叠；不同phase查询之间禁止在同一秒重叠。'
)
template = template.replace(
    '不同phase查询不得在同一秒重叠（首尾相接可以）；',
    '不同phase查询不得在同一秒重叠；闭区间无空档衔接时，前段末秒e对应后段最早起秒e+1；'
)
template = template.replace(
    '先在作用域内规范连续段并区分真实空档，',
    '先依据完整视频规范连续段并区分真实空档，'
)
template = template.replace(
    '不同查询之间允许重叠；',
    '不同instrument查询之间、不同triplet查询之间允许重叠，不同phase查询之间禁止在同一秒重叠；'
)

notes = list(draft['design_notes']) + [
    '人工复核修正：Calot 三角的中文解释为胆囊三角；保留源类别名 carlot-triangle-dissection。',
    '人工复核补充：七阶段的简短语义定义；闭区间相邻边界须从 e+1 起；所有跨查询重叠表述明确排除 phase。',
    '人工复核澄清：单帧模糊可结合前后视觉证据判断目标；先识别真实连续事件，再裁剪父范围，最后过滤短段。',
    'Claude 获得的是五个训练视频的 240 张带时间戳抽样帧和 296 条完整发布答案，没有连续观看五条完整视频；其输出尚未由 Gemini 标注结果验证。',
    '解剖名称核对来源：https://seer.cancer.gov/seertools/glossary/view/547f19e4e4b0d96583303f5a/',
]
result = {
    'version': 'reviewed_v1',
    'system_prompt': system,
    'user_template': template,
    'design_notes': notes,
    'provenance': {
        'author_model': 'claude-opus-5-5',
        'reviewer': 'Codex',
        'training_video_ids': ['VID13', 'VID43', 'VID70', 'VID35', 'VID79'],
        'training_queries': 296,
        'sampled_frames': 240,
        'gemini_annotation_started': False,
        'evaluation_started': False,
    },
}
assert '颈动脉' not in system
assert '不同查询之间允许重叠' not in system + template
assert '首尾相接' not in system + template
categories = json.loads((root / 'claude_context.json').read_text())['categories']['phase']
assert all(f'- {name}：' in system for name in categories.values())
for token in ['parent_predicted_segments', 'end-start>=3', 'N-1', 'predictions', 'segments']:
    assert token in system
assert not any(vid in system + template for vid in result['provenance']['training_video_ids'])
for name, content in [('system_prompt', system), ('user_template', template)]:
    (root / f'{name}.txt').write_text(content + '\n')
(root / 'design_notes.txt').write_text('\n'.join('- ' + note for note in notes) + '\n')
(root / 'prompt_reviewed_v1.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
print(json.dumps({'status': 'validated', 'system_chars': len(system), 'template_chars': len(template), 'files': ['system_prompt.txt', 'user_template.txt', 'design_notes.txt', 'prompt_reviewed_v1.json']}, ensure_ascii=False))
