import {GENERIC, clock, isChosen} from './model.mjs';
import {$, button, esc, icon, option} from './ui.mjs';

const span = p => clock(p.start_sec, true) + ' – ' + clock(p.end_sec, true);
const hint = text => `<div class="hint">${icon('info')}<span>${text}</span></div>`;
const primary = (action, label) => button(action, label + icon('forward'), 'primary');
const titleFor = (p, list) => list.find(item => item.code === p.standard_phase_code)?.title ||
  (p.standard_phase_code ? p.phase_name_zh || p.standard_phase_code : p.rough_pending ? '待确认' : '待选阶段');

export function coarsePanel(doc, packs, index) {
  const list = packs[GENERIC].phases;
  const p = doc.phases[index];
  const legacy = p.standard_phase_code && !list.some(item => item.code === p.standard_phase_code);
  $('sheet').innerHTML = `<div class="phase-title"><h2>选择手术阶段</h2>
    <div class="sub" id="phaseMeta"><span>第 ${index + 1} 段</span><span>${span(p)}</span></div></div>
    ${legacy ? `<p class="sub">已保留原标注「${esc(titleFor(p, list))}」。可以选择下方通用阶段进行修改。</p>` : ''}
    <div class="options ${list.length % 2 ? 'odd' : ''}" role="group" aria-label="手术阶段选择">
    ${list.map(item => button('choose', '<span class="dot"></span>' + esc(item.title),
      'choice', `style="--phase:${esc(item.color)}" title="${esc(item.hint || item.name)}" data-code="${esc(item.code)}" aria-pressed="${p.standard_phase_code === item.code}"`)).join('')}
    ${button('pending', icon('clock') + '待确认', 'choice pending', `aria-pressed="${Boolean(p.rough_pending)}" title="暂时无法判断，可保留此标记，之后返回粗标修改"`)}
    </div>
    ${hint('阶段变化时按 <kbd>K</kbd> 切分，再选择新阶段。')}`;
  $('actions').innerHTML = primary('advance', '完成粗标');
  updateCount(doc);
}

export function updateCount(doc) {
  const g = doc.guide;
  const total = doc.phases.length;
  if (g.step === 'coarse') {
    const pending = doc.phases.filter(p => p.rough_pending).length;
    const chosen = doc.phases.filter(isChosen).length - pending;
    const missing = total - chosen - pending;
    const detail = [missing && '还差 ' + missing + ' 段', pending && pending + ' 段待确认'].filter(Boolean).join(' · ');
    $('count').innerHTML = `已选 ${chosen} / ${total} 段${detail ? '<span>' + detail + '</span>' : ''}`;
  } else if (g.step === 'confirm') {
    $('count').textContent = g.deferred ? '术式待定' : '已完成 ' + total + ' 段粗标';
  } else $('count').textContent = '术式已确认';
}

export function confirmPanel(doc, packs) {
  const g = doc.guide;
  const target = g.target_pack_id;
  const ctx = g.clinical_context || {};
  const scale = target ? packs[target]?.difficulty_scale : null;
  const moduleOpen = $('modules')?.open || Boolean(g.module_text || ctx.scope_mode || ctx.bailout_conversion);
  const preset = target && target === g.preset_pack_id;
  $('sheet').innerHTML = `<h2>确认本例术式</h2>
    <p class="sub">已标阶段和时间会保留。确认后继续标注本例的关键时刻和并发动作。</p>
    <label class="field" for="procedure">实际手术名称${preset ? '（已预填，可更正）' : ''}
      <select id="procedure">${option('', '请选择术式', target)}
        ${Object.entries(packs).map(([key, pack]) => option(key, pack.title, target)).join('')}
      </select>
    </label>
    ${target === GENERIC ? `<label class="field" for="otherName">实际术式名称
      <input id="otherName" type="text" maxlength="100" autocomplete="off" placeholder="请填写手术名称" value="${esc(g.custom_name)}"></label>` : ''}
    ${scale ? `<label class="field" for="severityGrade">${esc(scale.label_zh)}
      <select id="severityGrade">
        ${scale.options.map(item => option(item.code, item.label_zh, ctx.severity_grade || '')).join('')}
      </select>
    </label>` : ''}
    ${target === 'appendectomy' ? `<label class="check-field"><input type="checkbox" id="preexistingPerf"${ctx.preexisting_perforation ? ' checked' : ''}><span>术前已存在原发穿孔（选填）</span></label>` : ''}
    ${target ? `<details id="modules" ${moduleOpen ? 'open' : ''}><summary>补充模块 / 镜种 / 中转（选填）</summary>
        <label class="field" for="moduleText"><span class="quiet">复合手术模块（多项用顿号分隔）</span>
        <input type="text" id="moduleText" maxlength="500" autocomplete="off" placeholder="填写实际完成的操作模块" value="${esc(g.module_text)}"></label>
        <div class="field-row">
          <label class="field" for="scopeMode"><span class="quiet">镜种</span>
            <select id="scopeMode">
              ${[['', '不填'], ['2D', '2D 腹腔镜'], ['3D', '3D 腹腔镜'], ['unknown', '无法判断']].map(([v, l]) => option(v, l, ctx.scope_mode || '')).join('')}
            </select>
          </label>
          <label class="field" for="bailoutMode"><span class="quiet">是否中转 / Bailout</span>
            <select id="bailoutMode">
              ${[['', '否 / 常规完成'], ['bailout_modified', '是 · 改术式/次全切除'], ['converted_open', '是 · 中转开腹']].map(([v, l]) => option(v, l, ctx.bailout_conversion || '')).join('')}
            </select>
          </label>
        </div>
      </details>` : ''}
    ${g.deferred ? '<p class="quiet" id="deferredHint">已暂存。可以切换病例，稍后回来继续确认。</p>' : ''}`;
  $('actions').innerHTML = button('back', icon('left') + '返回粗标', 'flat') +
    button('defer', g.deferred ? '已暂存' : '稍后确认', 'secondary', g.deferred ? 'disabled' : '') +
    primary('confirm', '确认并进入精标');
  updateCount(doc);
}

export function donePanel(doc, packs) {
  const l0 = doc.l0_metadata;
  const ctx = l0.clinical_context || {};
  const ctxParts = [];
  if (ctx.severity_scale && ctx.severity_grade) {
    const scaleName = ctx.severity_scale === 'parkland' ? 'Parkland' : ctx.severity_scale === 'gomes' ? 'Gomes' : ctx.severity_scale;
    ctxParts.push(`${scaleName} ${ctx.severity_grade} 级`);
  }
  if (ctx.preexisting_perforation) ctxParts.push('原发穿孔');
  if (ctx.scope_mode && ctx.scope_mode !== 'unknown') ctxParts.push(ctx.scope_mode);
  if (ctx.bailout_conversion === 'bailout_modified') ctxParts.push('Bailout 改术式');
  if (ctx.bailout_conversion === 'converted_open') ctxParts.push('中转开腹');
  const list = packs[GENERIC].phases;
  $('sheet').innerHTML = `<h2 class="done-title">${icon('check')}术式已确认</h2>
    <p class="procedure">${esc(l0.procedure_name_zh)}</p>
    ${l0.procedure_modules?.length ? `<p class="quiet">${esc(l0.procedure_modules.join('、'))}</p>` : ''}
    ${ctxParts.length ? `<p class="quiet">${esc(ctxParts.join(' · '))}</p>` : ''}
    <p class="sub">L1 粗标共 ${doc.phases.length} 段</p>
    <div class="preview-list">${doc.phases.map((p, i) =>
      `<div class="preview-line row">${button('locate', icon('replay') + span(p), 'plain time-link', `data-index="${i}"`)}
      <strong>${esc(titleFor(p, list))}</strong></div>`).join('')}</div>
    <hr>${button('export', icon('download') + '下载本例标注 JSON', 'full')}`;
  $('actions').innerHTML = button('edit_coarse', '修改粗标', 'flat') +
    button('reopen', '修改术式', 'secondary') + primary('fine', '继续精标');
  updateCount(doc);
}
