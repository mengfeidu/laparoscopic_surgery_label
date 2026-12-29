// Host the upstream editor on the same case document as the guided L1 pass.
// The editor owns all event, action, timeline, shortcut and QC behaviour.
import {$, icon, notify} from './ui.mjs';
import {GENERIC} from './model.mjs';
import {CaseSession, fineFields, bindRecovery} from './session.mjs';

const nameOf = item => item.display_name.replace(/^病例\s*\((\d+)\)$/, '病例 $1');

// Keep the original help in the inspector, leaving room for the tracks on smaller displays.
function compactInstructions() {
  for (const [panel, note, head, text] of [
    ['tabL2', '.field-guide', '.field-label-row', '打点说明'],
    ['tabL3', '.l3-banner > div', '.l3-banner', '动作说明'],
  ]) {
    const card = $(panel).querySelector(note);
    const row = $(panel).querySelector(head);
    const toggle = document.createElement('button');
    toggle.className = 'fine-hint';
    toggle.innerHTML = icon('info') + text;
    card.id = panel + 'Help';
    card.hidden = true;
    toggle.setAttribute('aria-controls', card.id);
    toggle.setAttribute('aria-expanded', 'false');
    toggle.onclick = () => {
      card.hidden = !card.hidden;
      toggle.setAttribute('aria-expanded', String(!card.hidden));
    };
    row.append(toggle);
    if (panel === 'tabL2') row.after(card);
    else row.append(card);
  }
}

function decorateHeader() {
  compactInstructions();
  const brand = document.querySelector('.brand');
  brand.innerHTML = '<img src="/static/icon.svg" width="28" height="28" alt=""><strong>手术精标</strong>';
  const back = document.createElement('button');
  back.className = 'btn-secondary';
  back.id = 'overview';
  back.setAttribute('aria-label', '阶段总览');
  back.title = '查看本例的 L1 阶段和术式';
  back.innerHTML = icon('left') + '<span>阶段总览</span>';
  brand.after(back);

  const more = document.createElement('details');
  more.className = 'fine-tools';
  more.innerHTML = `<summary aria-label="更多工具" title="更多工具">${icon('more')}</summary>
    <div class="fine-popover"><div class="fine-extra"></div></div>`;
  $('btnExport').before(more);
  const list = more.querySelector('.fine-popover');
  list.append(document.querySelector('.mode-switch'), $('btnThemeToggle'), $('btnExamplesModal'),
    $('btnL0Modal'), $('btnScanNonSurgical'), $('btnHelp'));
  $('btnExamplesModal').textContent = '填写示例';
  $('btnHelp').textContent = '快捷键说明';
  $('btnExport').innerHTML = icon('download') + '导出标注';
  $('btnUndo').innerHTML = icon('undo');
  $('btnRedo').innerHTML = icon('redo');
  $('btnUndo').setAttribute('aria-label', '撤销');
  $('btnRedo').setAttribute('aria-label', '重做');
  $('btnSplitPhase').innerHTML = icon('cut') + '切分阶段 <kbd>K</kbd>';
  $('btnQuickEvent').innerHTML = icon('marker') + '打关键点 <kbd>E</kbd>';
  $('packSelect').title = '精标模板 · 切换事件与动作选项，保留术式和通用阶段';
  document.querySelector('label[for="packSelect"]').textContent = '精标模板';
  const template = document.createElement('span');
  template.className = 'template-caption';
  template.textContent = '精标模板';
  $('packSelect').before(template);
  $('saveStatus').id = 'saveState';
  $('saveState').setAttribute('role', 'status');
  document.querySelectorAll('.tab-btn').forEach((tab, i) => {
    tab.firstChild.textContent = ['L1  手术阶段', 'L2  关键时刻 ', 'L3  并发动作 '][i];
  });
  const compact = matchMedia('(max-width: 926px)');
  const sync = () => {
    const extras = more.querySelector('.fine-extra');
    if (compact.matches) extras.append($('btnQcStatus'), template, $('packSelect'));
    else {
      $('saveState').before($('btnQcStatus'));
      document.querySelector('.selector-group').append(template, $('packSelect'));
    }
  };
  compact.addEventListener('change', sync);
  sync();
  document.addEventListener('click', e => {
    if (!more.contains(e.target) || list.contains(e.target.closest('button'))) more.open = false;
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && more.open) {
      more.open = false;
      more.querySelector('summary').focus();
    }
  });
  return back;
}

export function createFineHost({state, videoEl, applyUiMode, switchInspectorTab, seekGlobal, rebuildPackMaps}) {
  const back = decorateHeader();
  let session, leaving = false;
  const endpoint = path => '/api/cases/' + encodeURIComponent(state.caseId) + '/' + path;
  const setBusy = busy => { $('app').inert = busy; };
  setBusy(true);

  function initialCase() {
    const cid = new URLSearchParams(location.search).get('case');
    if (!state.cases.some(c => c.case_id === cid)) throw new Error('未找到当前病例');
    for (const [i, c] of state.cases.entries()) {
      const step = c.step === 'done' ? '精标' : c.step === 'confirm' ? '确认术式' : '粗标';
      $('caseSelect').options[i].textContent = nameOf(c) + ' · ' + step;
    }
    return cid;
  }

  async function prepare() {
    const ann = state.annotation;
    if (state.meta.case_id !== state.caseId || ann.case_id !== state.caseId) {
      throw new Error('请检查本例视频与标注是否匹配');
    }
    if (ann.guide.step !== 'done') throw new Error('请先在引导页确认本例术式');
    const packs = state.packsData.packs;
    // L1 must stay generic even if the user switches the fine template.
    for (const pack of Object.values(packs)) {
      pack.phases = packs[GENERIC].phases;
      pack.high_risk_phase_codes = packs[GENERIC].high_risk_phase_codes;
    }
    const pid = ann.guide.fine_pack_id || ann.l0_metadata.procedure_pack_id;
    ann.pack_id = packs[pid] ? pid : GENERIC;
    ann.l3_focus_windows ??= [];
    ann.l3_actions ??= [];
    ann.key_events ??= [];
    // Never take the write revision from an undo snapshot.
    session = new CaseSession({...ann, guide: {...ann.guide}}, () => {}, {fine: true});
    await session.recover();
    Object.assign(ann, fineFields(session.doc));
    document.title = nameOf(ann) + ' · 精细标注 | 手术视频标注';
    try { sessionStorage.setItem('guide-current', state.caseId); } catch { /* optional */ }
  }

  function syncTemplate() {
    if ($('packSelect').value !== state.annotation.pack_id) {
      $('packSelect').value = state.annotation.pack_id;
      rebuildPackMaps();
    }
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
    $('caseSelect').value = state.caseId;
    setBusy(true);
    videoEl.pause();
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

  function ready() {
    applyUiMode('full');
    switchInspectorTab('l2');
    let position = session.doc.guide.fine_position || 0;
    try {
      const last = sessionStorage.getItem('fine-time:' + state.caseId);
      if (last !== null && Number.isFinite(+last)) position = +last;
    } catch { /* optional */ }
    if (position > 0) seekGlobal(position, false);
    back.onclick = () => leave(state.caseId, true);
    bindRecovery(() => session, async fn => {
      try { await fn(); } catch { /* CaseSession shows recovery options. */ }
    }, setBusy);
    if (!session.version) session.status('saved');
    setBusy(false);
    videoEl.addEventListener('pause', checkpoint);
    const flushOnHide = () => {
      checkpoint();
      if (!session.failed) session.flush().catch(() => {});
    };
    window.addEventListener('pagehide', flushOnHide);
    document.addEventListener('visibilitychange', () => { if (document.hidden) flushOnHide(); });
  }

  async function exportBundle() {
    await session.flush();
    return fetch(endpoint('export'), {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({case_id: state.caseId, revision: session.doc.guide.revision}),
    });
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

  return {initialCase, prepare, ready, syncTemplate, scheduleSave, switchCase: leave, exportBundle, failBoot};
}
