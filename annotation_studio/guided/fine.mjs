// Host the v3 single-stage L2/L3 fine editor on the same case document as the guided L1 pass.
// Guided (/) owns Step 1 (generic L1 coarse segmentation) & Procedure Confirmation;
// /fine owns Step 2 (L2 V2 key events) & Step 3 (L3 triplets) with revision-aware saves.
import {$, icon} from './ui.mjs';
import {GENERIC} from './model.mjs';
import {CaseSession, fineFields, bindRecovery} from './session.mjs';
import {mountAccountControl, redirectToLogin} from './account.mjs';

const nameOf = item => item.display_name.replace(/^病例\s*\((\d+)\)$/, '病例 $1');

function decorateFineHeader() {
  document.body.classList.add('guided-fine-mode');
  const brand = document.querySelector('.brand');
  if (brand) {
    brand.innerHTML = '<img src="/static/icon.svg" width="24" height="24" alt=""><strong>手术精标</strong>';
  }
  const back = document.createElement('button');
  back.type = 'button';
  back.className = 'btn-secondary';
  back.id = 'overview';
  back.setAttribute('aria-label', '阶段总览');
  back.title = '返回阶段总览（查看或修改 L1 粗标与术式）';
  back.innerHTML = icon('left') + '<span>阶段总览</span>';
  brand?.after(back);

  const l1Pill = document.querySelector('[data-stage-btn="l1"]');
  if (l1Pill) {
    l1Pill.classList.add('done-step');
    l1Pill.title = 'L1 通用阶段已完成，点击返回阶段总览修改粗标或术式';
    const numEl = l1Pill.querySelector('.step-num');
    if (numEl) numEl.textContent = '✓';
  }

  const backL1Btn = $('btnBackToL1');
  if (backL1Btn) backL1Btn.textContent = '← 返回阶段总览';

  const statusEl = $('saveStatus');
  if (statusEl) {
    statusEl.id = 'saveState';
    statusEl.setAttribute('role', 'status');
  }

  const undoBtn = $('btnUndo');
  if (undoBtn) {
    undoBtn.innerHTML = icon('undo');
    undoBtn.setAttribute('aria-label', '撤销');
  }
  const redoBtn = $('btnRedo');
  if (redoBtn) {
    redoBtn.innerHTML = icon('redo');
    redoBtn.setAttribute('aria-label', '重做');
  }
  const exportBtn = $('btnExport');
  if (exportBtn) {
    exportBtn.innerHTML = icon('download') + '导出标注';
  }

  const rightBar = document.querySelector('.topbar-right');
  if (rightBar && !document.getElementById('fineAccountBtn')) {
    const accBtn = document.createElement('button');
    accBtn.type = 'button';
    accBtn.id = 'fineAccountBtn';
    accBtn.hidden = true;
    const statusElRef = $('saveState') || $('saveStatus');
    if (statusElRef) statusElRef.after(accBtn);
    else rightBar.prepend(accBtn);
    mountAccountControl(accBtn);
  }

  return back;
}

export function createFineHost({state, getVideoEl, setActiveStage, seekGlobal, rebuildPackMaps}) {
  const back = decorateFineHeader();
  let session;
  let leaving = false;
  const endpoint = path => '/api/cases/' + encodeURIComponent(state.caseId) + '/' + path;
  const setBusy = busy => { $('app').inert = busy; };
  setBusy(true);

  function initialCase() {
    const cid = new URLSearchParams(location.search).get('case');
    if (!state.cases.some(c => c.case_id === cid)) throw new Error('未找到当前病例');
    const caseSel = $('caseSelect');
    for (const [i, c] of state.cases.entries()) {
      const step = c.step === 'done' ? '精标' : c.step === 'confirm' ? '确认术式' : '粗标';
      if (caseSel.options[i]) caseSel.options[i].textContent = nameOf(c) + ' · ' + step;
    }
    return cid;
  }

  async function prepare() {
    const ann = state.annotation;
    if (state.meta.case_id !== state.caseId || ann.case_id !== state.caseId) {
      throw new Error('请检查本例视频与标注是否匹配');
    }
    if (ann.guide?.step !== 'done') throw new Error('请先在引导页确认本例术式');
    const packs = state.packsData.packs;
    // Keep L1 phase vocabulary strictly generic across all fine templates.
    for (const pack of Object.values(packs)) {
      pack.phases = packs[GENERIC].phases;
      pack.high_risk_phase_codes = packs[GENERIC].high_risk_phase_codes;
    }
    const pid = ann.guide.fine_pack_id || ann.l0_metadata?.procedure_pack_id;
    ann.pack_id = packs[pid] ? pid : GENERIC;
    ann.procedure_confirmed = true;
    ann.l3_focus_windows ??= [];
    ann.l3_actions ??= [];
    ann.key_events ??= [];
    // Never take the write revision from an undo snapshot.
    session = new CaseSession({...ann, guide: {...ann.guide}}, () => {}, {fine: true});
    await session.recover();
    Object.assign(ann, fineFields(session.doc));
    ann.procedure_confirmed = true;
    document.title = nameOf(ann) + ' · 精细标注 | 手术视频标注';
    try { sessionStorage.setItem('guide-current', state.caseId); } catch { /* optional */ }
  }

  function syncTemplate() {
    rebuildPackMaps();
  }

  function scheduleSave() {
    if (!session) return;
    Object.assign(session.doc, fineFields(state.annotation));
    session.doc.guide.fine_position = state.globalTime;
    session.change();
  }

  function checkpoint() {
    try { sessionStorage.setItem('fine-time:' + state.caseId, String(state.globalTime)); } catch { /* optional */ }
  }

  async function leave(cid, overview = false) {
    if (leaving || !session) return;
    leaving = true;
    const caseSel = $('caseSelect');
    if (caseSel) caseSel.value = state.caseId;
    setBusy(true);
    const vEl = getVideoEl?.();
    if (vEl) vEl.pause();
    checkpoint();
    try {
      await session.flush();
      const params = new URLSearchParams({case: cid});
      if (overview) params.set('view', 'overview');
      location.replace('/?' + params);
    } catch {
      leaving = false;
      setBusy(false);
    }
  }

  function openOverview() {
    return leave(state.caseId, true);
  }

  function ready() {
    setActiveStage(state.annotation.l2_confirmed ? 'l3' : 'l2', {skipProcedureGate: true});
    let position = session.doc.guide.fine_position || 0;
    try {
      const last = sessionStorage.getItem('fine-time:' + state.caseId);
      if (last !== null && Number.isFinite(+last)) position = +last;
    } catch { /* optional */ }
    if (position > 0) seekGlobal(position, false);
    back.onclick = () => openOverview();
    bindRecovery(() => session, async fn => {
      try { await fn(); } catch { /* CaseSession shows recovery options. */ }
    }, setBusy);
    if (!session.version) session.status('saved');
    setBusy(false);
    const vEl = getVideoEl?.();
    vEl?.addEventListener('pause', checkpoint);
    const flushOnHide = () => {
      checkpoint();
      if (!session.failed) session.flush().catch(() => {});
    };
    window.addEventListener('pagehide', flushOnHide);
    document.addEventListener('visibilitychange', () => { if (document.hidden) flushOnHide(); });
  }

  async function exportBundle() {
    await session.flush();
    const res = await fetch(endpoint('export'), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({case_id: state.caseId, revision: session.doc.guide.revision}),
    });
    if (res.status === 401) redirectToLogin();
    return res;
  }

  function failBoot(error) {
    console.error(error);
    $('saveError').hidden = false;
    $('errorText').textContent = '精标工作台加载失败。请重新载入，或返回本例的阶段总览。';
    $('saveCopy').hidden = true;
    $('retrySave').textContent = '重新载入';
    $('retrySave').onclick = () => location.reload();
    $('loadLatest').hidden = false;
    $('loadLatest').textContent = '阶段总览';
    $('loadLatest').onclick = () => location.replace('/?view=overview&case=' +
      encodeURIComponent(new URLSearchParams(location.search).get('case') || ''));
  }

  return {
    initialCase,
    prepare,
    ready,
    syncTemplate,
    scheduleSave,
    switchCase: leave,
    openOverview,
    exportBundle,
    failBoot,
  };
}
