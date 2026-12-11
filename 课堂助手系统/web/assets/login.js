let mode = 'login';
let role = 'student';

const $ = (id) => document.getElementById(id);
const errBox = $('authError');
const submit = $('authSubmit');

function setMode(next) {
  mode = next;
  $('tabLogin').classList.toggle('on', next === 'login');
  $('tabRegister').classList.toggle('on', next === 'register');
  $('registerOnly').hidden = next !== 'register';
  submit.textContent = next === 'register' ? '创建账号并进入' : '进入工作台';
  errBox.hidden = true;
}

$('tabLogin').onclick = () => setMode('login');
$('tabRegister').onclick = () => setMode('register');
$('rolePick').querySelectorAll('button').forEach((b) => {
  b.onclick = () => {
    role = b.dataset.role;
    $('rolePick').querySelectorAll('button').forEach((x) => x.classList.toggle('on', x === b));
  };
});

function showError(text) {
  errBox.textContent = text || '操作失败，请重试';
  errBox.hidden = false;
}

$('authForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  errBox.hidden = true;
  const username = $('username').value.trim();
  const password = $('password').value;
  if (!username || !password) return showError('请填用户名和密码');
  submit.disabled = true;
  submit.textContent = mode === 'login' ? '登录中…' : '创建中…';
  try {
    const url = mode === 'login' ? '/api/auth/login' : '/api/auth/register';
    const body = mode === 'login'
      ? { username, password }
      : { username, password, role, display_name: $('displayName').value.trim() || username };
    const res = await fetch(url, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `服务器返回 ${res.status}`);
    localStorage.setItem('ct_token', data.token);
    localStorage.setItem('ct_user', JSON.stringify(data.user));
    location.href = '/portal';
  } catch (err) {
    showError(err.message);
    submit.disabled = false;
    submit.textContent = mode === 'login' ? '进入工作台' : '创建账号并进入';
  }
});

setMode('login');
