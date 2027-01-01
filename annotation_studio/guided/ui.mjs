export const $ = id => document.getElementById(id);
export const esc = raw => String(raw ?? '').replace(/[&<>"']/g, c => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
})[c]);

// Used by the L1 page and the original editor's guided entry point.
document.body.insertAdjacentHTML('beforeend', `  <div class="guide-toast" id="notice" role="status" hidden></div>
  <div id="saveError" role="alert" hidden>
    <span id="errorText"></span>
    <button id="retrySave">重试保存</button>
    <button id="saveCopy">下载本页草稿</button>
    <button id="loadLatest" hidden>重新载入</button>
  </div>
  <dialog id="modal" aria-labelledby="modalTitle">
    <div class="dialog-head">
      <h2 id="modalTitle"></h2>
      <button class="flat" id="closeModal" data-icon="close" aria-label="关闭"></button>
    </div>
    <div id="modalBody"></div>
    <div id="modalButtons"></div>
  </dialog>
`);

const shapes = {
  film: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 9h18M3 15h18M8 5v4m0 6v4m8-14v4m0 6v4"/>',
  more: '<circle cx="5" cy="12" r="1.1"/><circle cx="12" cy="12" r="1.1"/><circle cx="19" cy="12" r="1.1"/>',
  marker: '<path d="M6 21V3l13 4.5L6 12"/>',
  track: '<path d="M4 4h16v5H4zM4 15h16v5H4zM9 9v6"/>',
  play: '<path d="M6 4.8a1 1 0 0 1 1.6-.9l12 7.2a1 1 0 0 1 0 1.8l-12 7.2a1 1 0 0 1-1.6-.9z"/>',
  pause: '<rect x="5.5" y="4" width="4" height="16" rx=".8"/><rect x="14.5" y="4" width="4" height="16" rx=".8"/>',
  back5: '<path d="M3 9a9 9 0 1 1 .5 8M3 4v5h5M14.5 9h-4l-.5 3h2.5a2.3 2.3 0 1 1-2.3 3.3"/>',
  next5: '<path d="M21 9a9 9 0 1 0-.5 8M21 4v5h-5M14 9h-4l-.5 3H12a2.3 2.3 0 1 1-2.3 3.3"/>',
  left: '<path d="m14.5 5-7 7 7 7"/>', right: '<path d="m9.5 5 7 7-7 7"/>',
  forward: '<path d="m13 5 7 7-7 7M4 12h16"/>',
  cut: '<circle cx="5.6" cy="6" r="3.1"/><circle cx="5.6" cy="18" r="3.1"/><path d="m8 8 12.5 12M8 16 20.5 4"/>',
  merge: '<path d="M3 5h5v14H3zM16 5h5v14h-5zM8 12h8m-5-3 2.5 3L11 15"/>',
  undo: '<path d="M4 10h10a6 6 0 0 1 0 12h-3M4 10l6-6M4 10l6 6" transform="translate(0 -1)"/>',
  redo: '<path d="M20 10H10a6 6 0 0 0 0 12h3M20 10l-6-6m6 6-6 6" transform="translate(0 -1)"/>',
  expand: '<path d="M3 9V3h6m6 0h6v6m0 6v6h-6m-6 0H3v-6"/>',
  shrink: '<path d="M9 3v6H3m12-6v6h6M3 15h6v6m6 0v-6h6"/>',
  fit: '<path d="M3 5v14M21 5v14M6 12h12m-3-3 3 3-3 3m-6-6-3 3 3 3"/>',
  plus: '<path d="M4 12h16M12 4v16"/>', minus: '<path d="M4 12h16"/>',
  check: '<circle cx="12" cy="12" r="9"/><path d="m8 12 2.5 2.5L16 9"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11.5v5M12 7.5v.4"/>',
  help: '<circle cx="12" cy="12" r="9"/><path d="M9.2 9a2.9 2.9 0 1 1 4.4 2.6c-1 .6-1.6 1.1-1.6 2.1M12 17v.1"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  close: '<path d="M5 5l14 14M19 5 5 19"/>',
  download: '<path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/>',
  replay: '<path d="M3 10a9 9 0 1 1 .7 6M3 4v6h6"/><path d="m11 9 5 3-5 3z"/>',
};
export const icon = name => `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">${shapes[name]}</svg>`;
for (const el of document.querySelectorAll('[data-icon]')) el.insertAdjacentHTML('afterbegin', icon(el.dataset.icon));

export const button = (action, text, cls = '', attributes = '') =>
  `<button type="button" data-action="${action}" class="${cls}" ${attributes}>${text}</button>`;
export const option = (value, title, selected) =>
  `<option value="${esc(value)}"${selected === value ? ' selected' : ''}>${esc(title)}</option>`;

let toastTimer;
export function notify(message, duration = 3400) {
  clearTimeout(toastTimer);
  $('notice').textContent = message;
  $('notice').hidden = false;
  toastTimer = setTimeout(() => $('notice').hidden = true, duration);
}

export function ask(title, html, buttons) {
  $('modalTitle').textContent = title;
  $('modalBody').innerHTML = html;
  $('modalButtons').innerHTML = buttons.map(([id, label, cls]) => button(id, label, cls)).join('');
  const dialog = $('modal');
  dialog.returnValue = '';
  dialog.showModal();
  return new Promise(resolve => dialog.addEventListener('close', () => resolve(dialog.returnValue), {once: true}));
}

$('closeModal').onclick = () => $('modal').close('');
$('modalButtons').onclick = e => {
  const b = e.target.closest('button');
  if (b) $('modal').close(b.dataset.action);
};

export function downloadJson(doc, suffix) {
  const uid = doc.guide?.annotator_id || doc.l0_metadata?.annotator_id || '';
  const url = URL.createObjectURL(new Blob([JSON.stringify(doc, null, 2) + '\n'], {type: 'application/json'}));
  const a = document.createElement('a');
  a.href = url;
  a.download = doc.case_id + (uid ? '_' + uid : '') + '_' + suffix + '.json';
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export async function request(path, options) {
  let response;
  try {
    response = await fetch(path, {cache: 'no-store', signal: AbortSignal.timeout(12000), ...options});
  } catch {
    throw new Error('无法连接到服务，请检查网络或服务状态。');
  }
  const body = await response.json().catch(() => ({}));
  if (response.status === 401) {
    location.replace('/login?next=' + encodeURIComponent(location.pathname + location.search));
    const error = new Error(body.error || '请先登录');
    error.status = 401;
    throw error;
  }
  if (!response.ok) {
    const error = new Error(body.error || '读取数据失败');
    error.status = response.status;
    throw error;
  }
  return body;
}
