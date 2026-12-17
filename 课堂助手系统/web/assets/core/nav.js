/* 站点条：同标签站内切换。挂载点 <div id="sitebar"></div>，没有就自动插到 body 最前。 */
(function () {
  const params = new URLSearchParams(location.search);
  const code = params.get('code') || '';
  const token = params.get('token') || '';
  const name = params.get('name') || '';

  function withCtx(path) {
    const q = new URLSearchParams();
    if (code) q.set('code', code);
    if (token) q.set('token', token);
    if (name) q.set('name', name);
    const s = q.toString();
    return s ? `${path}?${s}` : path;
  }

  const SITES = [
    { path: '/portal', label: '工作台', roles: ['teacher', 'admin', 'student'] },
    { path: '/teacher', label: '上课', roles: ['teacher', 'admin'] },
    { path: '/content', label: '上课内容', roles: ['teacher', 'admin', 'student'] },
    { path: '/review', label: '复习', roles: ['teacher', 'admin', 'student'] },
    { path: '/mindmap', label: '导图', roles: ['teacher', 'admin', 'student'] },
  ];

  function render(role) {
    const host = document.getElementById('sitebar') || (() => {
      const d = document.createElement('div');
      d.id = 'sitebar';
      document.body.insertBefore(d, document.body.firstChild);
      return d;
    })();

    const list = SITES.filter((s) => !role || s.roles.includes(role));
    const here = location.pathname.replace(/\/$/, '') || '/portal';

    host.className = 'sitebar';
    document.documentElement.classList.toggle('sb-has-code', !!code);
    host.innerHTML = `
      <a class="sb-brand" href="${withCtx('/portal')}"><span class="sb-dot">听</span><span>课堂听讲助手</span></a>
      <nav class="sb-nav">${list.map((s) => {
        const on = here === s.path ? ' class="on"' : '';
        return `<a href="${withCtx(s.path)}"${on}>${s.label}</a>`;
      }).join('')}</nav>
      <div class="sb-right">
        ${code ? `<a class="sb-code" href="${withCtx('/portal')}" title="当前课堂，点回工作台">课程码 ${code}</a>` : ''}
        <span class="sb-role">${role === 'admin' ? '管理员' : role === 'student' ? '学生' : role === 'teacher' ? '教师' : '访客'}</span>
      </div>`;

    // 站点条已经吸顶，各页自己的顶栏不要再粘一层
    const old = document.querySelector('.topbar, .topnav');
    if (old) {
      document.documentElement.classList.add('has-sitebar');
      // 旧顶栏里几乎没东西的页面（只剩一个返回按钮），整条藏掉，别留一条空白带
      const items = old.querySelectorAll('button, .pill, .title, h1, h2, .nav-btn');
      if (items.length <= 1) old.classList.add('sb-thin');
    }
  }

  // 先把结构画出来（不依赖后端），再按角色收窄。
  // 注意：teacher 页 query 里的 token 是课堂 teacher_token，不能当登录凭证用，登录态一律读 ct_token。
  render('');
  const auth = localStorage.getItem('ct_token') || '';
  fetch('/api/auth/me', { headers: auth ? { Authorization: `Bearer ${auth}` } : {} })
    .then((r) => (r.ok ? r.json() : null))
    .then((d) => {
      const u = (d && d.user) || null;
      if (!u) return;
      if (u.role) render(u.role);
      const role = document.querySelector('.sitebar .sb-role');
      if (role && (u.display_name || u.username)) {
        const nm = u.display_name || u.username;
        role.textContent = `${nm} · ${u.role === 'admin' ? '管理员' : u.role === 'teacher' ? '教师' : '学生'}`;
      }
    })
    .catch(() => {});
})();