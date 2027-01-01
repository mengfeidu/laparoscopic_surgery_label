import {GENERIC, checkSegments, clock, isChosen, mergePrevious, moveBoundary,
        selectPhase, splitSegment, unwatched} from './model.mjs';
import {$, ask, downloadJson, esc, icon, notify, option, request} from './ui.mjs';
import {CaseSession, bindRecovery} from './session.mjs';
import {Player} from './player.mjs';
import {coarsePanel, confirmPanel, donePanel, updateCount} from './panels.mjs';
import {mountAccountControl} from './account.mjs';

let cases = [], packs, session, authUser = null;
let locked = false, drag;
const undo = [], redo = [];
const doc = () => session.doc;
const guide = () => doc().guide;
const player = new Player(
  i => {
    if (locked || drag || !session) return;
    if (guide().step === 'coarse') coarsePanel(doc(), packs, i);
    updateEditTools();
  },
  () => { if (!locked && !drag && session) session.change(250); },
);

function setBusy(value) {
  locked = value;
  $('work').inert = $('footer').inert = value;
  $('cases').disabled = $('help').disabled = value;
  $('work').setAttribute('aria-busy', String(value));
}

async function exclusive(fn) {
  if (locked || drag) return;
  setBusy(true);
  try { await fn(); }
  catch (error) {
    if (!session?.failed && error.status !== 400) notify(error.message || '操作失败，请重试。');
  } finally { setBusy(false); }
}

function refreshCases() {
  $('cases').innerHTML = cases.map(c => {
    const name = c.display_name.replace(/^病例\s*\((\d+)\)$/, '病例 $1');
    const label = c.step === 'done' ? '精标' : c.deferred ? '术式待定'
      : c.step === 'confirm' ? '确认术式' : (c.selected || c.total > 1) ? '粗标中' : '';
    return option(c.case_id, label ? name + ' · ' + label : name, doc().case_id);
  }).join('');
  $('caseCount').textContent = '共 ' + cases.length + ' 例';
}

function updateSummary(saved) {
  const c = cases.find(c => c.case_id === saved.case_id);
  if (!c || saved.case_id !== doc().case_id) return;
  const was = [c.step, c.deferred, c.selected, c.total].join('/');
  Object.assign(c, {step: saved.guide.step, deferred: saved.guide.deferred,
                    selected: saved.phases.filter(isChosen).length, total: saved.phases.length});
  if (was !== [c.step, c.deferred, c.selected, c.total].join('/')) refreshCases();
}

function updateEditTools() {
  const step = guide().step;
  $('editTools').hidden = step !== 'coarse';
  $('taskLevel').hidden = step !== 'coarse';
  $('undo').disabled = !undo.length;
  $('redo').disabled = !redo.length;
}

function render(resetScroll = false) {
  const ann = doc();
  const step = guide().step;
  player.doc = ann;
  player.titles = packs[GENERIC].phases;
  player.update(player.time);
  player.lane();
  updateEditTools();
  document.body.dataset.step = step;
  const annotatorId = guide().annotator_id || ann.l0_metadata?.annotator_id || '';
  const badge = $('annotatorBadge');
  if (badge && !authUser) {
    badge.hidden = !annotatorId;
    badge.textContent = annotatorId ? '专家：' + annotatorId : '';
    badge.disabled = true;
  }
  const title = {coarse: '阶段粗标', confirm: '术式确认', done: '阶段总览'}[step];
  $('taskName').textContent = title;
  document.title = ann.display_name + ' · ' + title + ' | 手术视频标注';
  const scroll = $('sheet').scrollTop;
  if (step === 'coarse') coarsePanel(ann, packs, player.index);
  else if (step === 'confirm') confirmPanel(ann, packs);
  else donePanel(ann, packs);
  $('sheet').scrollTop = resetScroll ? 0 : scroll;
  if (resetScroll && matchMedia('(max-width: 795px)').matches) window.scrollTo(0, 0);
  refreshCases();
}

function enterFine(cid) {
  location.replace('/fine?' + new URLSearchParams({case: cid}));
}

async function openCase(cid, overview = false) {
  if (session) {
    $('cases').value = doc().case_id;
    player.pause();
  }
  await exclusive(async () => {
    if (session) await session.flush();
    try {
      const [meta, ann, list] = await Promise.all([
        request('/api/cases/' + cid + '/meta'), request('/api/cases/' + cid + '/annotation'), request('/api/cases'),
      ]);
      if (meta.case_id !== ann.case_id || cid !== ann.case_id) throw new Error('病例与视频不匹配');
      try { sessionStorage.setItem('guide-current', cid); } catch { /* optional */ }
      if (ann.guide.step === 'done' && !overview) return enterFine(cid);
      const route = new URLSearchParams({case: cid});
      if (ann.guide.step === 'done') route.set('view', 'overview');
      history.replaceState(null, '', '/?' + route);
      const next = new CaseSession(ann, updateSummary);
      await next.recover();
      session = next;
      cases = list.cases;
      undo.length = redo.length = 0;
      $('loader').hidden = true;
      $('work').hidden = $('footer').hidden = false;
      $('saveError').hidden = $('notice').hidden = true;
      if (!session.version) session.status('saved');
      player.titles = packs[GENERIC].phases;
      player.attach(meta, ann);
      render(true);
    } catch (error) {
      if (!session) showStartupError(error);
      else throw error;
    }
  });
}

function showStartupError(error) {
  $('loadText').textContent = error.message || '本机病例读取失败。';
  $('loader').hidden = false;
  $('reload').hidden = false;
}

async function start() {
  authUser = await mountAccountControl($('annotatorBadge'));
  if (authUser && $('annotatorBadge')) $('annotatorBadge').disabled = false;
  const [list, vocab] = await Promise.all([request('/api/cases'), request('/api/packs')]);
  cases = list.cases;
  packs = vocab.packs;
  if (!cases.length) throw new Error('本机目录中没有可用病例。');
  let cid;
  try { cid = sessionStorage.getItem('guide-current'); } catch { /* optional */ }
  const params = new URLSearchParams(location.search);
  const fromLink = cases.find(c => c.case_id === params.get('case'));
  await openCase(fromLink?.case_id || cases.find(c => c.case_id === cid)?.case_id || cases[0].case_id,
    Boolean(fromLink && params.get('view') === 'overview'));
}

$('cases').onchange = e => { const id = e.target.value; e.target.blur(); openCase(id); };
$('reload').onclick = () => location.reload();

function snapshot() {
  return structuredClone({phases: doc().phases, position: player.time});
}

function remember(state) {
  undo.push(state);
  if (undo.length > 80) undo.shift();
  redo.length = 0;
  guide().deferred = false;
  session.change();
  render();
}

function restore(from, to) {
  if (!from.length || guide().step !== 'coarse') return;
  player.pause();
  to.push(snapshot());
  const saved = from.pop();
  doc().phases = saved.phases;
  guide().deferred = false;
  player.seek(saved.position);
  session.change();
  render();
}

function choose(code) {
  if (guide().step !== 'coarse') return;
  const phase = doc().phases[player.index];
  const item = player.titles.find(p => p.code === code);
  if (item ? phase.standard_phase_code === code : phase.rough_pending) return;
  const before = snapshot();
  selectPhase(phase, item, !item);
  remember(before);
  const target = item ? $('sheet').querySelector('[data-code="' + code + '"]') : $('sheet').querySelector('[data-action=pending]');
  if (target) target.focus({preventScroll: true});
}

function split() {
  if (guide().step !== 'coarse') return;
  player.pause();
  const index = player.index;
  const phase = doc().phases[index];
  const before = snapshot();
  const id = 'ph_' + crypto.randomUUID();
  if (!splitSegment(doc().phases, index, player.time, id)) {
    return notify('切分点离边界太近，请先定位到片段内部。');
  }
  player.seek(phase.end_sec);
  remember(before);
}

async function merge() {
  if (!player.index || guide().step !== 'coarse') return;
  player.pause();
  const i = player.index, phases = doc().phases;
  const right = phases[i], left = phases[i - 1];
  if (isChosen(right) && (right.standard_phase_code !== left.standard_phase_code ||
      Boolean(right.rough_pending) !== Boolean(left.rough_pending))) {
    const answer = await ask('合并相邻片段', `<p>第 ${i + 1} 段会并入第 ${i} 段，保留第 ${i} 段的阶段。合并后可以撤销。</p>`,
      [['cancel', '取消'], ['merge', '合并', 'primary']]);
    if (answer !== 'merge') return;
  }
  const before = snapshot();
  mergePrevious(phases, i);
  remember(before);
}

$('lane').onpointerdown = e => {
  const handle = e.target.closest('[data-handle]');
  if (!handle || e.button !== 0 || locked || guide().step !== 'coarse') return;
  e.preventDefault();
  player.pause();
  drag = {index: Number(handle.dataset.handle), before: snapshot(), moved: false};
  $('lane').setPointerCapture(e.pointerId);
};
$('lane').onpointermove = e => {
  if (!drag) return;
  const at = moveBoundary(doc().phases, drag.index, player.pointerTime(e));
  drag.moved = true;
  player.loadAt(at);
  player.lane();
  const meta = $('phaseMeta');
  if (meta) meta.innerHTML = `<span>调整分界</span><span>${clock(at, true)}</span>`;
};
function endDrag(cancel = false) {
  if (!drag) return;
  const {index, before, moved} = drag;
  drag = null;
  if (!moved) return;
  if (cancel) {
    doc().phases = before.phases;
    player.seek(before.position);
    render();
    return;
  }
  player.checkpoint();
  remember(before);
}
$('lane').onpointerup = () => endDrag();
$('lane').onpointercancel = () => endDrag(true);
$('lane').onlostpointercapture = () => endDrag();
$('lane').onkeydown = e => {
  if (!e.target.matches('[data-handle]') || !['ArrowLeft', 'ArrowRight'].includes(e.key)) return;
  e.stopPropagation();
  e.preventDefault();
  const i = Number(e.target.dataset.handle);
  const before = snapshot();
  const at = moveBoundary(doc().phases, i, doc().phases[i].start_sec + (e.key === 'ArrowRight' ? 0.2 : -0.2));
  player.seek(at);
  remember(before);
  $('lane').querySelector('[data-handle="' + i + '"]').focus({preventScroll: true});
};

async function transition(action, extra) {
  await session.transition(action, extra);
  if (action === 'confirm') return enterFine(doc().case_id);
  history.replaceState(null, '', '/?' + new URLSearchParams({case: doc().case_id}));
  undo.length = redo.length = 0;
  render(true);
}

async function finishCoarse() {
  player.pause();
  await exclusive(async () => {
    await session.flush();
    const issue = checkSegments(doc().phases, player.duration);
    if (issue) {
      player.go(issue.index);
      guide().position = player.time;
      session.change();
      render(true);
      notify(issue.message, 4800);
      return;
    }
    const gaps = unwatched(guide().watched, player.duration);
    const left = gaps.reduce((s, [a,b]) => s + b - a, 0);
    let reviewAcknowledged = false;
    if (left > .25 && !guide().watch_confirmed) {
      const first = gaps.find(([a,b]) => b - a >= .25) || gaps[0];
      const label = left >= 60 ? Math.floor(left / 60) + ' 分 ' + Math.floor(left % 60) + ' 秒' : Math.ceil(left) + ' 秒';
      const choice = await ask('还有 ' + label + ' 未播放',
        `<p>本机尚未播放的区间从 <b>${clock(first[0], true)}</b> 开始。可以回看片段，也可以在已审阅视频的情况下继续确认术式。</p>
         <p class="quiet">继续时会保留实际播放记录。</p>`,
        [['continue', '已审阅，继续'], ['watch', '回看未播放片段', 'primary']]);
      if (choice === 'watch') {
        player.seek(first[0]);
        guide().position = player.time;
        session.change();
        render();
        player.play();
        return;
      }
      if (choice !== 'continue') return;
      reviewAcknowledged = true;
    }
    await transition('advance', {reviewAcknowledged});
  });
}

async function confirmProcedure() {
  player.pause();
  const g = guide();
  if (!g.target_pack_id) {
    $('procedure').focus();
    return notify('请选择实际术式，或点“稍后确认”。');
  }
  if (g.target_pack_id === GENERIC && !g.custom_name.trim()) {
    $('otherName').focus();
    return notify('请填写实际术式名称。');
  }
  await exclusive(() => transition('confirm'));
}

function changeProcedure(target) {
  const g = guide();
  if (g.target_pack_id === target) return;
  player.pause();
  g.target_pack_id = target;
  g.deferred = false;
  g.module_text = target === doc().l0_metadata.procedure_pack_id
    ? (doc().l0_metadata.procedure_modules || []).join('、') : '';
  // Reset procedure-specific severity grade if switching to a different scale
  const ctx = {...(g.clinical_context || {})};
  const nextScale = packs[target]?.difficulty_scale?.scale_id || '';
  if (ctx.severity_scale !== nextScale) {
    delete ctx.severity_scale;
    delete ctx.severity_grade;
  }
  if (target !== 'appendectomy') delete ctx.preexisting_perforation;
  g.clinical_context = ctx;
  undo.length = redo.length = 0;
  session.change();
  render(true);
  if (target === GENERIC) $('otherName').focus();
}

async function handleAction(e) {
  const b = e.target.closest('button[data-action]');
  if (!b || locked || drag) return;
  const i = Number(b.dataset.index);
  const action = b.dataset.action;
  switch (action) {
    case 'choose': return choose(b.dataset.code);
    case 'pending': return choose('');
    case 'advance': return finishCoarse();
    case 'back':
    case 'edit_coarse':
    case 'reopen':
      player.pause();
      return exclusive(() => transition(action));
    case 'confirm': return confirmProcedure();
    case 'locate':
      player.go(i);
      return;
    case 'defer':
      player.pause();
      guide().deferred = true;
      session.change();
      return exclusive(async () => {
        await session.flush();
        render();
        notify('已暂存，之后打开本例会回到术式确认。');
      });
    case 'export':
      player.pause();
      return exclusive(async () => { await session.flush(); downloadJson(doc(), '标注'); });
    case 'fine':
      player.pause();
      return exclusive(async () => { await session.flush(); enterFine(doc().case_id); });
  }
}

$('sheet').onclick = $('actions').onclick = handleAction;
$('sheet').onpointerdown = e => {
  if (guide().step === 'confirm' && e.target.closest('button, select, input')) player.pause();
};
$('sheet').onchange = e => {
  if (e.target.id === 'procedure') return changeProcedure(e.target.value);
  if (['severityGrade', 'preexistingPerf', 'scopeMode', 'bailoutMode'].includes(e.target.id)) {
    const g = guide();
    const ctx = {...(g.clinical_context || {})};
    if (e.target.id === 'severityGrade') {
      const val = e.target.value;
      const scaleId = packs[g.target_pack_id]?.difficulty_scale?.scale_id || '';
      if (val && scaleId) {
        ctx.severity_scale = scaleId;
        ctx.severity_grade = val;
      } else {
        delete ctx.severity_scale;
        delete ctx.severity_grade;
      }
    } else if (e.target.id === 'preexistingPerf') {
      if (e.target.checked) ctx.preexisting_perforation = true;
      else delete ctx.preexisting_perforation;
    } else if (e.target.id === 'scopeMode') {
      if (e.target.value) ctx.scope_mode = e.target.value;
      else delete ctx.scope_mode;
    } else if (e.target.id === 'bailoutMode') {
      if (e.target.value) ctx.bailout_conversion = e.target.value;
      else delete ctx.bailout_conversion;
    }
    g.clinical_context = ctx;
    g.deferred = false;
    session.change();
  }
};
$('sheet').oninput = e => {
  if (!['otherName', 'moduleText'].includes(e.target.id)) return;
  guide()[e.target.id === 'otherName' ? 'custom_name' : 'module_text'] = e.target.value;
  guide().deferred = false;
  $('deferredHint')?.remove();
  const defer = $('actions').querySelector('[data-action=defer]');
  defer.textContent = '稍后确认';
  defer.disabled = false;
  updateCount(doc());
  session.change();
};
$('split').onclick = split;
$('merge').onclick = merge;
$('undo').onclick = () => restore(undo, redo);
$('redo').onclick = () => restore(redo, undo);
bindRecovery(() => session, exclusive, setBusy);
function applyGuidedTheme(mode) {
  const isLight = mode === 'soft-light';
  document.documentElement.classList.toggle('theme-soft-light', isLight);
  document.body.classList.toggle('theme-soft-light', isLight);
  const btn = $('themeToggle');
  if (btn) btn.textContent = isLight ? '☾ 深灰' : '☀ 浅灰';
  try { localStorage.setItem('laparo_theme', isLight ? 'soft-light' : 'soft-dark'); } catch { /* optional */ }
}
applyGuidedTheme((() => {
  try { return localStorage.getItem('laparo_theme') || 'soft-dark'; } catch { return 'soft-dark'; }
})());
$('themeToggle')?.addEventListener('click', () => {
  const next = document.body.classList.contains('theme-soft-light') ? 'soft-dark' : 'soft-light';
  applyGuidedTheme(next);
});

$('help').onclick = () => {
  player.pause();
  ask('标注操作说明', `<p>先选当前手术阶段，播放到阶段变化时按 <kbd>K</kbd>，为新的一段选择阶段。也可以先切分，稍后集中补选。</p>
    <dl class="shortcuts">
      <dt><kbd>空格</kbd></dt><dd>播放或暂停</dd>
      <dt><kbd>J</kbd> <kbd>L</kbd></dt><dd>后退或前进 5 秒</dd>
      <dt><kbd>←</kbd> <kbd>→</kbd></dt><dd>微调播放位置 0.2 秒</dd>
      <dt><kbd>K</kbd></dt><dd>在当前位置切分</dd>
      <dt><kbd>⌘ Z</kbd> <kbd>⇧ ⌘ Z</kbd></dt><dd>撤销或重做编辑</dd>
    </dl>
    <p>点击预览条跳转，点击阶段轨回到该段开头。粗标时可拖动分界线，合并时保留上一段的阶段。</p>
    <p>体外或不可辨的画面可单独标注。暂时拿不准的段可选“待确认”，之后可返回粗标修改。</p>`,
    [['ok', '知道了', 'primary']]);
};

document.addEventListener('keydown', e => {
  if (locked || drag || !session || $('modal').open || $('laparoAccountDialog')?.open || e.isComposing ||
      e.target.closest('input:not([type=range]), select, textarea, [contenteditable=true], summary, [role=slider]') ||
      (e.target.matches('input[type=range]') && e.key.startsWith('Arrow'))) return;
  const key = e.key.toLowerCase();
  if (guide().step === 'coarse' && (e.ctrlKey || e.metaKey) && key === 'z') {
    e.preventDefault();
    if (e.shiftKey) restore(redo, undo); else restore(undo, redo);
    return;
  }
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (key === ' ') { e.preventDefault(); if (!e.repeat) player.toggle(); }
  else if (guide().step === 'coarse' && key === 'k') { e.preventDefault(); if (!e.repeat) split(); }
  else if (['arrowleft', 'arrowright', 'j', 'l'].includes(key)) {
    e.preventDefault();
    const step = key.length === 1 || e.shiftKey ? 5 : .2;
    player.seek(player.time + (key === 'j' || key === 'arrowleft' ? -step : step));
  }
});

function pauseOnHide() {
  if (!session || locked) return;
  endDrag();
  player.pause();
  if (!session.failed) session.flush().catch(() => {});
}
document.addEventListener('visibilitychange', () => { if (document.hidden) pauseOnHide(); });
window.addEventListener('pagehide', pauseOnHide);
start().catch(showStartupError);
