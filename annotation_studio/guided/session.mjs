import {$, ask, downloadJson, icon, notify, request} from './ui.mjs';

// Serialise all writes for a case. If a label changes during a request, the next
// request sends the newer snapshot using the revision the server just returned.
export class CaseSession {
  constructor(doc, onSaved, {fine = false} = {}) {
    this.doc = doc;
    this.onSaved = onSaved;
    this.fine = fine;
    const uid = doc.guide?.annotator_id || doc.l0_metadata?.annotator_id || '';
    this.key = (fine ? 'guide-fine:' : 'guide-v1:') + (uid ? uid + ':' : '') + doc.case_id;
    this.version = 0;
    this.savedVersion = 0;
    this.active = null;
    this.sending = '';
    this.token = '';
    this.failed = false;
  }

  async recover() {
    let local;
    try { local = JSON.parse(sessionStorage.getItem(this.key)); } catch { return; }
    if (!local) return;
    const current = this.doc.guide;
    if (local.token === current.last_token) return this.clear();
    if (local.doc.guide.version === current.version && local.doc.guide.step === current.step &&
        JSON.stringify(local.doc.guide.signature) === JSON.stringify(current.signature) &&
        (local.doc.guide.revision === current.revision ||
         (local.sending && local.sending === current.last_token))) {
      if (this.fine) {
        Object.assign(this.doc, fineFields(local.doc));
        current.fine_position = local.doc.guide.fine_position;
      } else if (current.step === 'coarse') {
        this.doc.phases = local.doc.phases;
      }
      for (const key of ['position', 'watched', 'target_pack_id', 'custom_name', 'module_text', 'deferred', 'clinical_context']) {
        if (key in local.doc.guide) this.doc.guide[key] = local.doc.guide[key];
      }
      this.change();
      notify('已恢复本页未保存的进度。');
      return;
    }
    const answer = await ask('发现本页的旧草稿',
      '<p>本机已有更新的标注，旧草稿不会覆盖它。可以先下载旧草稿，再继续使用本机版本。</p>',
      [['local', '使用本机版本'], ['backup', '下载旧草稿再继续', 'primary']]);
    if (answer === 'backup') downloadJson(local.doc, '旧草稿');
    if (answer) this.clear();
  }

  clear() {
    try { sessionStorage.removeItem(this.key); } catch { /* Storage may be disabled. */ }
  }

  cache() {
    try {
      sessionStorage.setItem(this.key, JSON.stringify({doc: this.doc, token: this.token, sending: this.sending}));
    } catch { /* The server file is always authoritative. */ }
  }

  status(state, message = '') {
    this.failed = state === 'error';
    $('saveState').classList.toggle('problem', this.failed);
    $('saveState').innerHTML = state === 'saved' ? icon('check') + '已保存到本机'
      : this.failed ? '未保存' : state === 'pending' ? '等待保存' : '保存中…';
    if (this.failed) {
      $('saveError').hidden = false;
      $('errorText').textContent = message;
    } else if (state === 'saved') $('saveError').hidden = true;
  }

  change(delay = 320) {
    this.version++;
    this.token = crypto.randomUUID();
    this.cache();
    if (this.failed) return;
    this.status('pending');
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.flush().catch(() => {}), delay);
  }

  async write(action, extra = {}) {
    const doc = this.doc;
    const v = this.version;
    this.sending = action === 'save' ? this.token : crypto.randomUUID();
    const payload = JSON.stringify({
      case_id: doc.case_id, revision: doc.guide.revision, token: this.sending,
      action: this.fine ? 'fine' : action,
      ...(this.fine ? {edits: fineFields(doc), position: doc.guide.fine_position || 0} : {}),
      guide: doc.guide, ...extra,
      // The procedure page has no authority to replace or relabel timeline segments.
      ...(doc.guide.step === 'coarse' ? {phases: doc.phases} : {}),
    });
    this.status('saving');
    try {
      const result = await request('/api/cases/' + doc.case_id + '/annotation', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: payload,
        keepalive: document.hidden && new Blob([payload]).size < 60000,
      });
      if (action === 'save') {
        this.doc.guide.revision = result.guide.revision;
        this.doc.guide.last_token = result.guide.last_token;
        this.doc.updated_at = result.updated_at;
      } else {
        this.doc = result;
      }
      this.sending = '';
      this.savedVersion = v;
      if (this.version === v) {
        this.clear();
        this.status('saved');
      } else this.cache();
      this.onSaved(result);
      return result;
    } catch (error) {
      if (error.status === 400 && action !== 'save') {
        this.status('saved');
        notify(error.message);
      } else {
        this.status('error', error.message);
        $('loadLatest').hidden = error.status !== 409;
        $('retrySave').hidden = error.status === 409;
      }
      throw error;
    }
  }

  async flush() {
    clearTimeout(this.timer);
    while (this.version !== this.savedVersion || this.active) {
      if (!this.active) this.active = this.write('save').finally(() => { this.active = null; });
      await this.active;
    }
  }

  async transition(action, extra) {
    await this.flush();
    return this.write(action, extra);
  }
}

// Keep the editor's undo snapshots separate from the server revision and workflow state.
export function fineFields({pack_id, l0_metadata, phases, key_events, l2_confirmed, l3_actions, l3_focus_windows}) {
  return {pack_id, l0_metadata, phases, key_events, l2_confirmed, l3_actions, l3_focus_windows};
}

export function bindRecovery(getSession, exclusive, setBusy) {
  $('retrySave').onclick = () => exclusive(async () => {
    if (getSession().version === getSession().savedVersion) getSession().change();
    await getSession().flush();
    notify('已保存当前草稿，可以继续。');
  });
  $('saveCopy').onclick = () => downloadJson(getSession().doc, '本页草稿');
  $('loadLatest').onclick = async () => {
    const answer = await ask('载入本机最新版本', '<p>将先下载本页草稿，再载入其他页面已保存的版本。</p>',
      [['cancel', '取消'], ['reload', '下载并载入', 'primary']]);
    if (answer === 'reload') {
      downloadJson(getSession().doc, '本页草稿');
      setBusy(true);
      getSession().clear();
      location.reload();
    }
  };
}
