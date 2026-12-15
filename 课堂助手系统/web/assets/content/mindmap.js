/* 课堂思维导图页：只读接口，自动轮询，不占老师/学生的 WebSocket。 */
const el = (id) => document.getElementById(id);
let code = U.qs('code') || '';
let timer = null;
let lastKey = '';

if (!code) {
  el('mmJoin').hidden = false;
  el('mmStatus').textContent = '等课程码';
}

el('mmGo').onclick = () => {
  const v = el('mmCodeInput').value.trim();
  if (!/^\d{4}$/.test(v)) {
    el('mmEmptyText').textContent = '课程码是 4 位数字，看看老师屏幕上那个。';
    return;
  }
  location.href = `/mindmap?code=${encodeURIComponent(v)}`;
};
el('mmCodeInput').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') el('mmGo').click();
});
el('mmRefresh').onclick = () => load(true);
el('mmBack').onclick = () => {
  if (code) location.href = `/student?code=${encodeURIComponent(code)}`;
  else location.href = '/';
};

function branchHtml(b, i) {
  const page = b.page ? `<span class="mm-page">第 ${b.page} 页</span>` : '';
  const points = (b.children || []).map((c) => `
    <li><span class="dot"></span><span>${U.esc(c.text)}</span><em>${U.esc(c.time)}</em></li>`).join('');
  return `<div class="card mm-branch c${i % 5}">
      <h3>${U.esc(b.label || '这一段')}</h3>
      ${page}
      <ul class="mm-points">${points || '<li><span class="dot"></span><span>这一段还没有提炼出要点</span></li>'}</ul>
    </div>`;
}

function render(d) {
  el('mmCode').textContent = `课程 ${d.code}`;
  el('mmStatus').textContent = `自动刷新 · ${U.fmtClock(d.clock || 0)}`;
  el('mmTitle').textContent = d.root?.label || '本节课';
  el('mmSummary').textContent = d.root?.summary || '老师在讲，摘要还在攒。';
  el('mmRoot').textContent = d.root?.label || '本节课';
  el('mmMeta').innerHTML = `
    <span>分支 ${d.stats?.branches || 0}</span>
    <span>要点 ${d.stats?.points || 0}</span>
    <span>重点句 ${d.stats?.items || 0}</span>`;
  const branches = d.branches || [];
  el('mmBranches').innerHTML = branches.map(branchHtml).join('');
  const has = branches.length > 0;
  el('mmEmpty').hidden = has;
  el('mmCanvas').hidden = !has;
}

async function load(manual = false) {
  if (!code) return;
  if (manual) el('mmStatus').textContent = '刷新中…';
  try {
    // 优先读课后生成的那一版（老师点过"重新生成"就是模型版）；没有则退回规则版。
    // ai=1 只读缓存不触发模型，所以刷新页面不会烧 LLM。
    const res = await fetch(`/api/sessions/${code}/mindmap?ai=1`);
    if (res.status === 404) {
      el('mmStatus').textContent = '课堂不存在';
      el('mmEmpty').hidden = false;
      el('mmEmptyText').textContent = '这个课程码对应的课堂已经结束或被清理了，回课堂页重新加入，或在下面换一个码。';
      el('mmCanvas').hidden = true;
      el('mmJoin').hidden = false;
      return;
    }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const d = await res.json();
    const key = JSON.stringify([d.clock, d.stats, d.root, d.branches]);
    if (key !== lastKey || manual) {
      lastKey = key;
      render(d);
    }
  } catch (e) {
    el('mmStatus').textContent = '连接断了，重试中';
  }
}

load();
timer = setInterval(load, 4000);
window.addEventListener('beforeunload', () => clearInterval(timer));
