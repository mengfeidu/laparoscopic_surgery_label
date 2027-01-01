// Shared account pill + account settings / password change / logout dialog across L1, L2/L3, and Review pages.

const DIALOG_ID = 'laparoAccountDialog';
const STYLE_ID = 'laparoAccountStyle';

export function redirectToLogin() {
  const next = location.pathname + location.search;
  location.replace('/login?next=' + encodeURIComponent(next));
}

function ensureDialog() {
  let dialog = document.getElementById(DIALOG_ID);
  if (dialog) return dialog;
  if (!document.getElementById(STYLE_ID)) {
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
      #${DIALOG_ID} {
        background: var(--panel, #1d1f23);
        color: var(--text, #e3e6eb);
        border: 1px solid var(--border, #383b40);
        border-radius: 12px;
        padding: 20px;
        width: min(420px, calc(100vw - 24px));
        box-shadow: 0 20px 60px #0006;
        font: 14px/1.5 -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
      }
      #${DIALOG_ID}::backdrop { background: #0607089c; }
      #${DIALOG_ID} .acc-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; }
      #${DIALOG_ID} .acc-head h2 { margin: 0; font-size: 17px; color: var(--text-strong, #f6f7f9); }
      #${DIALOG_ID} .acc-id {
        padding: 9px 11px; border-radius: 8px; background: var(--panel-2, #292c31);
        border: 1px solid var(--border, #383b40); margin-bottom: 14px; font-size: 13px;
      }
      #${DIALOG_ID} .acc-id code { color: var(--accent, #48dfcf); font-weight: 600; }
      #${DIALOG_ID} .acc-section { display: grid; gap: 8px; padding-top: 12px; margin-top: 12px; border-top: 1px solid var(--border, #383b40); }
      #${DIALOG_ID} .acc-section h3 { margin: 0; font-size: 13.5px; color: var(--text-strong, #f6f7f9); }
      #${DIALOG_ID} label { display: grid; gap: 4px; font-size: 12.5px; color: var(--text-dim, #b4bac4); }
      #${DIALOG_ID} input {
        width: 100%; box-sizing: border-box; font: inherit; color: var(--text-strong, #f6f7f9);
        background: var(--panel-2, #292c31); border: 1px solid var(--border, #383b40);
        border-radius: 6px; padding: 7px 10px;
      }
      #${DIALOG_ID} .acc-row { display: flex; align-items: center; justify-content: flex-end; gap: 8px; margin-top: 4px; }
      #${DIALOG_ID} .acc-msg { min-height: 18px; font-size: 12.5px; color: var(--accent, #48dfcf); margin: 0; }
      #${DIALOG_ID} .acc-msg.err { color: var(--amber, #efc17a); }
      #${DIALOG_ID} button {
        font: inherit; cursor: pointer; border-radius: 6px; padding: 6px 12px;
        background: var(--panel-2, #292c31); color: var(--text, #e3e6eb);
        border: 1px solid var(--border, #383b40);
      }
      #${DIALOG_ID} button.primary {
        background: var(--action, #48dfcf); color: var(--on-action, #072825);
        border-color: transparent; font-weight: 600;
      }
      #${DIALOG_ID} .acc-foot {
        display: flex; align-items: center; justify-content: space-between;
        margin-top: 16px; padding-top: 12px; border-top: 1px solid var(--border, #383b40);
      }
      .account-pill-btn {
        font: 12.5px/1.3 inherit; color: var(--text-strong, #f6f7f9);
        background: var(--panel-2, #292c31); border: 1px solid var(--border, #383b40);
        border-radius: 999px; padding: 4px 10px; cursor: pointer; white-space: nowrap;
      }
      .account-pill-btn:hover { border-color: var(--accent, #48dfcf); }
    `;
    document.head.appendChild(style);
  }
  dialog = document.createElement('dialog');
  dialog.id = DIALOG_ID;
  dialog.innerHTML = `
    <div class="acc-head">
      <h2>账号与密码设置</h2>
      <button type="button" data-acc-close aria-label="关闭">✕</button>
    </div>
    <div class="acc-id">
      专家账号 ID：<code id="accUserId"></code>
      <div style="margin-top:4px;font-size:12px;color:var(--text-dim,#b4bac4)">导出标注包与审核报告时自动写入此 ID，且与其他专家数据完全隔离。</div>
    </div>
    <form id="accProfileForm" class="acc-section" style="border-top:0;margin-top:0;padding-top:0">
      <h3>显示姓名</h3>
      <label>姓名或昵称<input id="accDisplayName" type="text" maxlength="64" placeholder="例如：张医生"></label>
      <div class="acc-row">
        <p id="accProfileMsg" class="acc-msg" style="margin-right:auto"></p>
        <button type="submit">保存姓名</button>
      </div>
    </form>
    <form id="accPwdForm" class="acc-section">
      <h3>修改密码</h3>
      <label>当前密码<input id="accCurPwd" type="password" autocomplete="current-password" required minlength="6" maxlength="128"></label>
      <label>新密码（至少 6 位）<input id="accNewPwd" type="password" autocomplete="new-password" required minlength="6" maxlength="128"></label>
      <label>确认新密码<input id="accConfirmPwd" type="password" autocomplete="new-password" required minlength="6" maxlength="128"></label>
      <div class="acc-row">
        <p id="accPwdMsg" class="acc-msg" style="margin-right:auto"></p>
        <button type="submit" class="primary">修改密码</button>
      </div>
    </form>
    <div class="acc-foot">
      <button type="button" id="accLogoutBtn">退出登录</button>
      <button type="button" data-acc-close>关闭</button>
    </div>
  `;
  document.body.appendChild(dialog);
  for (const btn of dialog.querySelectorAll('[data-acc-close]')) {
    btn.onclick = () => dialog.close();
  }
  return dialog;
}

async function postJson(url, data) {
  const res = await fetch(url, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(data || {}),
  });
  const payload = await res.json().catch(() => ({}));
  if (res.status === 401) {
    redirectToLogin();
    throw new Error('请先登录');
  }
  if (!res.ok) throw new Error(payload.error || `请求失败（${res.status}）`);
  return payload;
}

export async function mountAccountControl(targetEl, {onUserChange} = {}) {
  if (!targetEl) return null;
  let me;
  try {
    const res = await fetch('/api/auth/me', {cache: 'no-store'});
    me = await res.json();
  } catch {
    return null;
  }
  if (!me?.auth_enabled || !me.authenticated || !me.user) return null;

  let currentUser = me.user;
  const dialog = ensureDialog();

  const renderLabel = () => {
    const label = currentUser.display_name && currentUser.display_name !== currentUser.user_id
      ? `${currentUser.display_name} (${currentUser.user_id})`
      : currentUser.user_id;
    targetEl.textContent = `专家：${label}`;
    targetEl.hidden = false;
    targetEl.classList.add('account-pill-btn');
    targetEl.title = '点击设置账号、修改密码或退出登录';
    targetEl.setAttribute('aria-haspopup', 'dialog');
  };
  renderLabel();

  const setMsg = (id, text, isErr = false) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = text;
    el.classList.toggle('err', isErr);
  };

  targetEl.onclick = () => {
    document.getElementById('accUserId').textContent = currentUser.user_id;
    document.getElementById('accDisplayName').value = currentUser.display_name || '';
    document.getElementById('accPwdForm').reset();
    setMsg('accProfileMsg', '');
    setMsg('accPwdMsg', '');
    dialog.showModal();
  };

  document.getElementById('accProfileForm').onsubmit = async e => {
    e.preventDefault();
    setMsg('accProfileMsg', '保存中…');
    try {
      const result = await postJson('/api/auth/profile', {
        display_name: document.getElementById('accDisplayName').value.trim(),
      });
      currentUser = result.user;
      renderLabel();
      onUserChange?.(currentUser);
      setMsg('accProfileMsg', '已保存');
    } catch (err) {
      setMsg('accProfileMsg', err.message, true);
    }
  };

  document.getElementById('accPwdForm').onsubmit = async e => {
    e.preventDefault();
    const newPwd = document.getElementById('accNewPwd').value;
    if (newPwd !== document.getElementById('accConfirmPwd').value) {
      setMsg('accPwdMsg', '两次输入的新密码不一致', true);
      return;
    }
    setMsg('accPwdMsg', '提交中…');
    try {
      await postJson('/api/auth/password', {
        current_password: document.getElementById('accCurPwd').value,
        new_password: newPwd,
      });
      document.getElementById('accPwdForm').reset();
      setMsg('accPwdMsg', '密码已更新');
    } catch (err) {
      setMsg('accPwdMsg', err.message, true);
    }
  };

  document.getElementById('accLogoutBtn').onclick = async () => {
    try { sessionStorage.clear(); } catch { /* optional */ }
    try { await fetch('/api/auth/logout', {method: 'POST'}); } catch { /* optional */ }
    location.replace('/login');
  };

  return currentUser;
}
