import {clock} from './model.mjs';
import {mountAccountControl, redirectToLogin} from './account.mjs';

const $ = id => document.getElementById(id);
const video = $('video');
const form = $('decision');
const labels = {correct: '正确', partial: '部分正确', incorrect: '错误', unobservable: '不可判断'};
const api = '/api/reviews';
let batch, currentCase, active, seekTo, busy = false, dirty = false, authUser = null;
let lastLayer = '', lastPending = true, mediaClip;
let queueLimit = 50;

async function request(path, data) {
  const res = await fetch(path, data ? {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data),
  } : undefined);
  if (res.status === 401) {
    redirectToLogin();
    throw new Error('请先登录');
  }
  if (res.status === 413) throw new Error('批次 JSON 请求超过 8 MiB，请拆成多批。');
  const payload = await res.json();
  if (!res.ok) throw new Error(payload.error || `请求失败（${res.status}）`);
  return payload;
}

function status(message, error = false, id = 'status') {
  $(id).textContent = message;
  $(id).classList.toggle('error', error);
}

function applyTheme(light) {
  document.documentElement.classList.toggle('theme-soft-light', light);
  $('theme').textContent = light ? '☾ 深灰' : '☀ 浅灰';
  try { localStorage.setItem('laparo_theme', light ? 'soft-light' : 'soft-dark'); } catch { /* optional */ }
}
try { applyTheme(localStorage.getItem('laparo_theme') === 'soft-light'); } catch { applyTheme(false); }
$('theme').onclick = () => applyTheme(!document.documentElement.classList.contains('theme-soft-light'));

function permitNavigation() {
  return !busy && (!dirty || window.confirm('当前评审意见未保存，确定离开这条吗？'));
}
window.addEventListener('beforeunload', e => {
  if (dirty || busy) { e.preventDefault(); e.returnValue = ''; }
});

async function exclusive(operation, errorId = 'status') {
  if (busy) return;
  busy = true;
  try {
    status('', false, errorId);
    await operation();
  } catch (error) {
    status(error.message || '操作失败', true, errorId);
  } finally {
    busy = false;
  }
}

function options(el, rows, selected) {
  el.replaceChildren(...rows.map(([value, name]) => new Option(name, value)));
  el.value = selected;
}

function button(name, handler) {
  const el = document.createElement('button');
  el.type = 'button';
  el.textContent = name;
  el.onclick = handler;
  return el;
}

function applySeek() {
  if (seekTo === undefined || video.readyState < 1) return;
  video.currentTime = Math.min(seekTo, Math.max(0, video.duration - 0.02));
  seekTo = undefined;
}
video.addEventListener('loadedmetadata', applySeek);
video.addEventListener('error', () => status('视频无法载入，请核对本机病例视频。', true));

function locate(vid, sec) {
  const src = `/api/cases/${encodeURIComponent(currentCase.case_id)}/video/${encodeURIComponent(vid)}`;
  video.pause();
  mediaClip = vid;
  $('videos').value = vid;
  seekTo = sec;
  if (video.getAttribute('src') !== src) video.src = src;
  else applySeek();
}

const formatRange = (start, end) => clock(start, true) + (end == null ? '' : `–${clock(end, true)}`);
const matchesLayer = item => !$('layer').value || $('layer').value === item.layer;
const visibleItems = c => c.items.filter(item => matchesLayer(item) &&
  (!$('pending').checked || !batch.decisions[item.id]));
const isVisible = item => item && matchesLayer(item) && (!$('pending').checked || !batch.decisions[item.id]);

function renderQueue() {
  const visible = visibleItems(currentCase);
  const items = visible.slice(0, queueLimit);
  if (active && !items.includes(active)) items.push(active);
  const nodes = items.map(item => {
    const li = document.createElement('li');
    const decision = batch.decisions[item.id];
    const el = button('', () => {
      if (item !== active && permitNavigation()) selectItem(item);
    });
    const name = document.createElement('strong');
    name.className = 'ellipsis';
    name.textContent = `${item.layer} · ${item.label}`;
    const time = document.createElement('span');
    time.className = 'quiet';
    time.textContent = `${item.video_id} ${formatRange(item.start_sec, item.end_sec)}`;
    const badge = document.createElement('span');
    badge.textContent = decision ? labels[decision.verdict] : '待审';
    el.append(name, badge, time);
    el.setAttribute('aria-current', item === active ? 'true' : 'false');
    li.append(el);
    return li;
  });
  if (visible.length > queueLimit) {
    const li = document.createElement('li');
    li.append(button('显示更多', () => { queueLimit += 50; renderQueue(); }));
    nodes.push(li);
  }
  $('queue').replaceChildren(...nodes);
  $('queueCount').textContent = `${visible.length} 条${$('pending').checked ? '待审' : ''}`;
  $('queueEmpty').hidden = !!nodes.length;
  $('queueEmpty').textContent = $('pending').checked ? '此筛选下没有待审条目。取消「仅待审」可复查。' : '此筛选下没有预测条目。';
}

function selectItem(item, jump = true) {
  active = item;
  dirty = false;
  form.hidden = !item;
  $('jump').disabled = !item;
  $('jumpEnd').disabled = item?.end_sec == null;
  if (item) {
    const saved = batch.decisions[item.id];
    $('timing').textContent = `${item.layer} · ${item.video_id} · 片内 ${formatRange(item.start_sec, item.end_sec)}`;
    $('prediction').textContent = item.label;
    $('description').textContent = item.prediction.description_zh || item.prediction.note_zh || '';
    $('raw').textContent = JSON.stringify(item.prediction, null, 2);
    $('rawFields').open = false;
    form.reset();
    $('note').value = saved?.note || '';
    for (const radio of form.elements.verdict) radio.checked = radio.value === saved?.verdict;
    if (jump) locate(item.video_id, Math.max(0, item.start_sec - (item.layer === 'L2' ? 2 : 0)));
  }
  renderQueue();
}

function renderSummary() {
  const score = batch.scores[0];
  $('score').textContent = score.accuracy_pct == null ? '批次正确率 —' :
    `批次正确率 ${score.accuracy_pct}%（${score.correct}/${score.scorable}）`;
  $('coverage').textContent = `已审 ${score.reviewed}/${score.total} 条${score.coverage_pct == null ? '' : ` · 覆盖率 ${score.coverage_pct}%`}`;
  $('missingCount').textContent = `不可判断 ${score.unobservable} · 漏标 ${score.omissions}`;
  const byCase = new Map(batch.scores.filter(s => s.layer === 'all').map(s => [s.case_id, s]));
  options($('cases'), batch.cases.map(c => {
    const s = byCase.get(c.case_id);
    return [c.case_id, `${c.display_name}（${s.reviewed}/${s.total}）`];
  }), currentCase?.case_id);
}

function renderOmissions() {
  const found = Object.values(batch.omissions).filter(o => o.case_id === currentCase.case_id);
  $('omissionDetails').hidden = !found.length;
  $('omissionSummary').textContent = `本例漏标（${found.length} 条）`;
  $('omissions').replaceChildren(...found.map(o => {
    const li = document.createElement('li');
    const jump = button(`${o.layer} · ${o.video_id} ${formatRange(o.sec, o.end_sec)}`, () => locate(o.video_id, o.sec));
    const remove = button('删除', () => {
      if (!busy && window.confirm('删除这条漏标记录？')) {
        exclusive(async () => { await update({action: 'delete_omission', omission_id: o.id}); status('已删除漏标'); });
      }
    });
    li.append(jump, remove, document.createTextNode(` ${o.note}`));
    return li;
  }));
}

function openCase(c, item = visibleItems(c)[0]) {
  currentCase = c;
  queueLimit = 50;
  renderSummary();
  options($('videos'), c.videos.map(v => [v.video_id, v.video_id]), c.videos[0]?.video_id);
  $('model').textContent = `模型：${c.model_name}`;
  $('markMissing').disabled = !c.videos.length;
  if (!item && c.videos.length) locate(c.videos[0].video_id, 0);
  selectItem(item);
  renderOmissions();
}

function showBatch(doc) {
  batch = doc;
  dirty = false;
  $('workspace').hidden = !doc;
  $('empty').hidden = !!doc;
  for (const [id, file] of [['csv', 'scores.csv'], ['json', 'report.json']]) {
    $(id).hidden = !doc;
    if (doc) $(id).href = `${api}/${doc.id}/${file}`;
  }
  history.replaceState(null, '', doc ? `/review?batch=${doc.id}` : '/review');
  if (doc) openCase(doc.cases.find(c => visibleItems(c).length) || doc.cases[0]);
  else { video.removeAttribute('src'); video.load(); }
}

async function loadBatchOptions(selected = '') {
  const payload = await request(api);
  if (!authUser) {
    $('reviewer').textContent = payload.reviewer_id ? `审核专家：${payload.reviewer_id}` : '本机审核';
  }
  options($('batches'), [['', '选择批次'], ...payload.batches.map(b => [
    b.id, `${b.title} · ${b.cases} 例`,
  ])], selected);
}

async function update(data) {
  Object.assign(batch, await request(`${api}/${batch.id}`, {
    revision: batch.revision, case_id: currentCase.case_id, ...data,
  }));
  renderSummary();
  renderOmissions();
}

$('batches').onchange = e => {
  const id = e.target.value;
  e.target.value = batch?.id || '';
  if (!permitNavigation()) return;
  exclusive(async () => {
    showBatch(id ? await request(`${api}/${id}`) : null);
    e.target.value = id;
  });
};
$('cases').onchange = e => {
  const next = batch.cases.find(c => c.case_id === e.target.value);
  if (next && permitNavigation()) openCase(next);
  else e.target.value = currentCase.case_id;
};
$('videos').onchange = e => {
  if (busy) e.target.value = mediaClip;
  else locate(e.target.value, 0);
};
$('layer').onchange = $('pending').onchange = () => {
  const keep = isVisible(active);
  if (busy || (!keep && !permitNavigation())) {
    $('layer').value = lastLayer;
    $('pending').checked = lastPending;
    return;
  }
  lastLayer = $('layer').value;
  lastPending = $('pending').checked;
  if (keep) renderQueue();
  else {
    queueLimit = 50;
    selectItem(visibleItems(currentCase)[0]);
  }
};
$('jump').onclick = () => { if (active) locate(active.video_id, active.start_sec); };
$('jumpEnd').onclick = () => { if (active?.end_sec != null) locate(active.video_id, active.end_sec); };
form.oninput = () => { dirty = true; };

form.onsubmit = e => {
  e.preventDefault();
  if (!active || busy) return;
  const verdict = form.elements.verdict.value;
  const note = $('note').value.trim();
  if (!note && ['partial', 'incorrect'].includes(verdict)) {
    status('请填写原因或建议改法。', true);
    $('note').focus();
    return;
  }
  exclusive(async () => {
    form.inert = true;
    try { await update({action: 'decision', item_id: active.id, verdict, note}); }
    finally { form.inert = false; }
    status('评审意见已保存');
    dirty = false;
    if (e.submitter?.value !== 'next') return selectItem(active, false);
    const index = currentCase.items.indexOf(active);
    const ordered = [...currentCase.items.slice(index + 1), ...currentCase.items.slice(0, index)];
    const next = ordered.find(x => matchesLayer(x) && !batch.decisions[x.id]);
    if (next) return selectItem(next);
    const otherCase = batch.cases.find(c => c !== currentCase &&
      c.items.some(x => matchesLayer(x) && !batch.decisions[x.id]));
    if (otherCase) return openCase(otherCase, otherCase.items.find(x => matchesLayer(x) && !batch.decisions[x.id]));
    selectItem(active, false);
    status('评审意见已保存。当前层级没有其他待审条目。');
  });
};

for (const el of document.querySelectorAll('[data-close]')) {
  el.onclick = () => { if (!busy) $(el.dataset.close).close(); };
}
for (const dialog of document.querySelectorAll('dialog')) {
  dialog.addEventListener('cancel', e => { if (busy) e.preventDefault(); });
}

$('openImport').onclick = () => {
  if (!permitNavigation()) return;
  status('', false, 'importError');
  $('importDialog').showModal();
};
$('importForm').onsubmit = e => {
  e.preventDefault();
  exclusive(async () => {
    const files = [...$('files').files];
    if (files.length > 100) throw new Error('每批最多 100 个文件，请拆成多批。');
    if (files.reduce((total, f) => total + f.size, 0) > 8 * 1024 * 1024) {
      throw new Error('每批请选总大小不超过 8 MiB 的文件，或拆成多批。');
    }
    const predictions = await Promise.all(files.map(async file => {
      try { return JSON.parse(await file.text()); }
      catch { throw new Error(`${file.name} 不是有效的 JSON 文件。`); }
    }));
    const doc = await request(api, {title: $('batchTitle').value, predictions});
    $('importDialog').close();
    $('importForm').reset();
    $('batches').append(new Option(`${doc.title} · ${doc.cases.length} 例`, doc.id));
    $('batches').value = doc.id;
    showBatch(doc);
    status('导入完成');
  }, 'importError');
};

function omissionLayerChanged() {
  $('omissionEndRow').hidden = $('omissionLayer').value === 'L2';
  $('omissionEnd').disabled = $('omissionEndRow').hidden;
}
$('omissionLayer').onchange = omissionLayerChanged;
$('markMissing').onclick = () => {
  if (busy || !$('videos').value) return;
  video.pause();
  $('omissionForm').reset();
  const clip = currentCase.videos.find(v => v.video_id === $('videos').value);
  $('omissionClip').textContent = `视频：${clip.video_id} · 可先定位到漏标画面再记录`;
  $('omissionSec').max = $('omissionEnd').max = clip.duration_sec;
  $('omissionSec').value = Math.min(clip.duration_sec, Math.round((seekTo ?? video.currentTime) * 1000) / 1000);
  $('omissionLayer').value = active?.layer || $('layer').value || 'L2';
  omissionLayerChanged();
  status('', false, 'omissionError');
  $('omissionDialog').showModal();
};
$('omissionForm').onsubmit = e => {
  e.preventDefault();
  exclusive(async () => {
    await update({action: 'omission', layer: $('omissionLayer').value, video_id: $('videos').value,
      sec: $('omissionSec').valueAsNumber, end_sec: $('omissionEnd').disabled || !$('omissionEnd').value
        ? null : $('omissionEnd').valueAsNumber, note: $('omissionNote').value});
    $('omissionDialog').close();
    $('omissionDetails').open = true;
    status('漏标已保存，不改变预测条目的正确率');
  }, 'omissionError');
};

$('caseNote').onclick = () => {
  if (busy) return;
  video.pause();
  $('caseText').value = batch.case_notes[currentCase.case_id]?.note || '';
  status('', false, 'caseError');
  $('caseDialog').showModal();
};
$('caseForm').onsubmit = e => {
  e.preventDefault();
  exclusive(async () => {
    await update({action: 'case_note', note: $('caseText').value});
    $('caseDialog').close();
    status('病例总评已保存');
  }, 'caseError');
};

exclusive(async () => {
  authUser = await mountAccountControl($('reviewer'));
  if (authUser) $('reviewer').disabled = false;
  const id = new URLSearchParams(location.search).get('batch') || '';
  await loadBatchOptions(id);
  if (id) showBatch(await request(`${api}/${encodeURIComponent(id)}`));
});
