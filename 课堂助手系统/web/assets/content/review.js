/* 课后复习页：把一节课的重点、导图、收藏、术语、全文收在一页。 */
const el = (id) => document.getElementById(id);
let code = U.qs('code') || '';
let name = (U.qs('name') || '').slice(0, 12);
let info = null;
let transcript = null;

if (!code) {
  el('rvStatus').textContent = '缺课程码';
  el('rvSummary').textContent = '链接里没有课程码。回到课堂页，从学生的「复习」按钮重新打开。';
  el('rvKeys').innerHTML = '<div class="empty">没有课程码，读不到这节课。</div>';
} else {
  boot();
}

async function get(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

async function boot() {
  el('rvCode').textContent = `课程 ${code}`;
  try {
    info = await get(`/api/sessions/${code}`);
  } catch (e) {
    el('rvStatus').textContent = '课堂不存在';
    el('rvTitle').textContent = '这节课不在了';
    el('rvSummary').textContent = '这节课已经结束并被清理了（服务重启或课堂过期）。';
    return;
  }
  el('rvTitle').textContent = info.title || '本节课';
  const c = info.counts || {};
  el('rvMeta').innerHTML = `
    <span>${c.items || 0} 条内容</span><span>${c.keypoints || 0} 条重点</span>
    <span>${c.terms || 0} 个术语</span><span>${c.todos || 0} 条作业/考点</span>`;
  el('rvStatus').textContent = '已归档';

  const [state, trans, map] = await Promise.all([
    get(`/api/sessions/${code}/state`),
    get(`/api/sessions/${code}/transcript`),
    get(`/api/sessions/${code}/mindmap`).catch(() => null),
  ]);
  transcript = trans;
  renderKeys(trans.items || []);
  renderMap(map);
  renderSide(state);
  renderFull(trans.items || []);
  el('rvSummary').textContent = state.snapshot?.digest?.text || '把这一节课的重点、导图和全文放在一起，复习时不用再翻聊天记录。';
  if (name) loadMarks(); else el('rvPerson').hidden = false;
}

function renderKeys(rows) {
  const keys = rows.filter((r) => !r.redacted && r.importance >= 2 && r.speaker === '师').slice(-20);
  el('rvKeyCount').textContent = `${keys.length} 条`;
  if (!keys.length) {
    el('rvKeys').innerHTML = '<div class="empty">这节课没有提炼出重点，可能老师还没开始讲。</div>';
    return;
  }
  el('rvKeys').innerHTML = keys.map((r) => `
    <div class="rv-key imp${r.importance}">
      <div class="rv-key-meta"><span>${U.esc(r.time)}</span><span>${U.kindLabel(r.kinds || [])}</span></div>
      <div class="rv-key-text">${U.esc(r.text)}</div>
    </div>`).join('');
}

function renderMap(map) {
  const bs = (map && map.branches) || [];
  if (!bs.length) {
    el('rvMap').innerHTML = '<div class="empty">还没有形成分支，等老师讲出定义、公式或考点后再看。</div>';
    return;
  }
  el('rvMap').innerHTML = bs.map((b) => `
    <div class="rv-branch">
      <b>${U.esc(b.label || '这一段')}</b>
      <ul>${(b.children || []).map((c) => `<li>${U.esc(c.text)}</li>`).join('')}</ul>
    </div>`).join('');
}

function renderSide(state) {
  const terms = Object.values(state.glossary || {});
  const todos = state.todos || [];
  const items = [];
  if (terms.length) {
    items.push('<div class="rv-side-head">术语</div>');
    terms.slice(0, 12).forEach((t) => {
      items.push(`<div class="rv-term"><b>${U.esc(t.term)}</b><span>${U.esc(t.definition || t.evidence || '')}</span></div>`);
    });
  }
  if (todos.length) {
    items.push('<div class="rv-side-head">作业 / 考点</div>');
    todos.slice(0, 8).forEach((t) => {
      items.push(`<div class="rv-term"><b>${t.kind === 'exam' ? '考点' : '作业'}</b><span>${U.esc(t.text)}</span></div>`);
    });
  }
  el('rvTerms').innerHTML = items.join('') || '<div class="empty">这节课没有术语或作业记录。</div>';
}

function renderFull(rows) {
  el('rvFullCount').textContent = `${rows.length} 句，按时间正序`;
  el('rvFull').innerHTML = rows.map((r) => `
    <div class="rv-p${r.importance >= 2 ? ' key' : ''}${r.speaker === '生' ? ' stu' : ''}">${U.esc(r.text)}</div>`
  ).join('') || '<div class="empty">还没有内容。</div>';
}

async function loadMarks() {
  if (!name) return;
  try {
    const d = await get(`/api/sessions/${code}/marks?name=${encodeURIComponent(name)}`);
    el('rvMarkCount').textContent = `${(d.items || []).length} 句`;
    if (!d.items || !d.items.length) {
      el('rvMarks').innerHTML = '<div class="empty">还没有收藏。课上点句子右上角的星标，就会出现在这里。</div>';
      return;
    }
    el('rvMarks').innerHTML = d.items.map((r) => `
      <div class="rv-mark"><span>${U.esc(r.time)}</span><div>${U.esc(r.text)}</div></div>`).join('');
    el('rvPerson').hidden = true;
  } catch (e) {
    el('rvMarks').innerHTML = '<div class="empty">收藏加载失败，稍后再试。</div>';
    el('rvPerson').hidden = false;
  }
}

el('rvLoad').onclick = () => {
  name = el('rvName').value.trim().slice(0, 12);
  if (!name) return;
  loadMarks();
};
el('rvName').addEventListener('keydown', (e) => { if (e.key === 'Enter') el('rvLoad').click(); });
el('rvNote').onclick = () => {
  if (!name) { el('rvPerson').hidden = false; el('rvName').focus(); return; }
  const a = document.createElement('a');
  a.href = `/api/sessions/${code}/my-note?name=${encodeURIComponent(name)}`;
  a.download = `复习笔记-${code}-${name}.md`;
  a.click();
};
el('rvBack').onclick = () => {
  if (code) location.href = `/student?code=${encodeURIComponent(code)}${name ? '&name=' + encodeURIComponent(name) : ''}`;
  else location.href = '/';
};
