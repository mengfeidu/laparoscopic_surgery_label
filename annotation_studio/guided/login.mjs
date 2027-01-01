const $ = id => document.getElementById(id);

function applyTheme(light) {
  document.documentElement.classList.toggle('theme-soft-light', light);
  document.body.classList.toggle('theme-soft-light', light);
  $('theme').textContent = light ? '☾ 深灰' : '☀ 浅灰';
  try { localStorage.setItem('laparo_theme', light ? 'soft-light' : 'soft-dark'); } catch { /* optional */ }
}
try { applyTheme(localStorage.getItem('laparo_theme') === 'soft-light'); } catch { applyTheme(false); }
$('theme').onclick = () => applyTheme(!document.documentElement.classList.contains('theme-soft-light'));

function safeNext() {
  const raw = new URLSearchParams(location.search).get('next') || '/';
  if (!raw.startsWith('/') || raw.startsWith('//')) return '/';
  return raw;
}

function showError(msg) {
  const box = $('errorBox');
  box.textContent = msg || '';
  box.hidden = !msg;
}

function setMode(mode) {
  const isReg = mode === 'register';
  $('tabLogin').setAttribute('aria-selected', String(!isReg));
  $('tabRegister').setAttribute('aria-selected', String(isReg));
  $('loginForm').hidden = isReg;
  $('registerForm').hidden = !isReg;
  $('authHeading').textContent = isReg ? '注册专家账号' : '专家账号登录';
  showError('');
  (isReg ? $('regUsername') : $('loginUsername')).focus();
}

$('tabLogin').onclick = () => setMode('login');
$('tabRegister').onclick = () => setMode('register');

async function postJson(url, data) {
  const res = await fetch(url, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(data),
  });
  const payload = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(payload.error || `请求失败（${res.status}）`);
  return payload;
}

$('loginForm').onsubmit = async e => {
  e.preventDefault();
  showError('');
  const btn = $('loginSubmit');
  btn.disabled = true;
  try {
    await postJson('/api/auth/login', {
      username: $('loginUsername').value.trim(),
      password: $('loginPassword').value,
    });
    location.replace(safeNext());
  } catch (err) {
    showError(err.message);
    btn.disabled = false;
  }
};

$('registerForm').onsubmit = async e => {
  e.preventDefault();
  showError('');
  const password = $('regPassword').value;
  if (password !== $('regConfirm').value) {
    showError('两次输入的密码不一致，请核对。');
    $('regConfirm').focus();
    return;
  }
  const btn = $('regSubmit');
  btn.disabled = true;
  try {
    await postJson('/api/auth/register', {
      username: $('regUsername').value.trim(),
      display_name: $('regDisplayName').value.trim(),
      password,
    });
    location.replace(safeNext());
  } catch (err) {
    showError(err.message);
    btn.disabled = false;
  }
};

(async () => {
  try {
    const res = await fetch('/api/auth/me', {cache: 'no-store'});
    const me = await res.json();
    if (!me.auth_enabled || me.authenticated) {
      location.replace(safeNext());
      return;
    }
    if (!me.allow_register) {
      $('tabRegister').hidden = true;
      $('registerClosedHint').hidden = false;
      $('tabs')?.classList.add('single');
    } else if (new URLSearchParams(location.search).get('mode') === 'register') {
      setMode('register');
      return;
    }
    $('loginUsername').focus();
  } catch {
    showError('无法连接服务端，请检查服务是否已启动。');
  }
})();
