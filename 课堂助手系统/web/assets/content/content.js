const CODE = new URLSearchParams(location.search).get('code') || '';
const QUERY_TOKEN = new URLSearchParams(location.search).get('token') || '';
const AUTH = localStorage.getItem('ct_token') || '';
let USER = null;
try { USER = JSON.parse(localStorage.getItem('ct_user') || 'null'); } catch (e) { USER = null; }
let teacherToken = QUERY_TOKEN;
let transcriptRows = [];
let mmData = null;
let currentSummary = null;

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[c]));

function toast(text) {
  const box = $('toast');
  box.textContent = text;
  box.classList.add('show');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => box.classList.remove('show'), 2600);
}

async function fetchJson(url, opt = {}) {
  const headers = Object.assign({}, opt.headers || {});
  if (AUTH) headers.Authorization = `Bearer ${AUTH}`;
  const res = await fetch(url, Object.assign({}, opt, { headers }));
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `服务器返回 ${res.status}`);
  return data;
}

async function resolveTeacherToken() {
  if (teacherToken) { $('btnEditSummary').hidden = false; return teacherToken; }
  if (!USER || !['teacher', 'admin'].includes(USER.role)) return '';
  try {
    const d = await fetchJson(`/api/sessions/${CODE}/access`);
    teacherToken = d.token || '';
    $('btnEditSummary').hidden = !teacherToken;
  } catch (e) { /* 学生或不是创建者，只能看 */ }
  return teacherToken;
}

document.querySelectorAll('.content-tabs button').forEach((b) => {
  b.onclick = () => {
    document.querySelectorAll('.content-tabs button').forEach((x) => x.classList.toggle('on', x === b));
    document.querySelectorAll('.content-panel').forEach((p) => p.classList.toggle('on', p.dataset.panel === b.dataset.tab));
  };
});

$('exportMd').href = `/api/sessions/${encodeURIComponent(CODE)}/content/export?fmt=md`;
$('exportHtml').href = `/api/sessions/${encodeURIComponent(CODE)}/content/export?fmt=html`;
$('exportHtml').target = '_blank';
$('fullClear').onclick = () => { $('fullSearch').value = ''; $('fullKey').checked = false; $('fullReview').checked = false; renderTimeline(); };
$('fullSearch').oninput = renderTimeline;
$('fullKey').onchange = renderTimeline;
$('fullReview').onchange = renderTimeline;
$('btnEditSummary').hidden = true;
$('btnEditCancel').onclick = () => $('editModal').classList.remove('show');
$('btnEditSave').onclick = async () => {
  try {
    await resolveTeacherToken();
    if (!teacherToken) throw new Error('只有本节课教师可以编辑');
    const points = $('editPoints').value.split('\n').map((line) => line.trim()).filter(Boolean).map((line) => {
      const m = line.match(/^(\d{1,2}:\d{2}(?::\d{2})?)\s+(.*)$/);
      return m ? { time: m[1], text: m[2] } : { time: '', text: line };
    });
    await fetchJson(`/api/sessions/${encodeURIComponent(CODE)}/summary/edit?token=${encodeURIComponent(teacherToken)}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ summary: $('editSummaryText').value.trim(), points }),
    });
    $('editModal').classList.remove('show');
    toast('摘要已保存');
    await loadSummary();
  } catch (e) { toast(e.message); }
};

async function loadSummary() {
  try {
    const d = await fetchJson(`/api/sessions/${encodeURIComponent(CODE)}/summary`);
    renderSummary(d.data || {}, d);
  } catch (e) {
    $('summaryText').textContent = e.message;
    $('aiTag').textContent = '读取失败';
  }
}

function renderSummary(data, envelope) {
  currentSummary = data;
  $('pageTitle').textContent = envelope.title || data.title || '课堂内容';
  $('pageMeta').textContent = `${envelope.status === 'ended' ? '已下课' : '课堂进行中'} · ${CODE} · 重点摘要 / 全记录 / 思维导图`;
  $('courseTag').textContent = envelope.title || '上课内容';
  const engine = data.engine || 'local';
  $('aiTag').textContent = data.ready === false ? '规则兜底' : (data.source === 'teacher' ? '教师修订' : data.source === 'model' ? '模型生成' : '本地规则');
  $('aiTag').className = 'tag ' + (data.source === 'model' || data.source === 'teacher' ? 'green' : 'orange');
  $('summaryHint').textContent = `生成引擎：${engine} · ${data.source === 'model' ? '已用知识库/课堂重点生成' : data.source === 'teacher' ? '老师已修订' : (data.note || '模型不可用，使用规则摘要')}`;
  $('summaryText').textContent = data.summary || '还没有摘要。';
  const points = data.points || [];
  $('pointList').innerHTML = points.length ? points.map((p) => `
    <div class="point-line"><span class="t">${esc(p.time || '—')}</span><span class="x">${esc(p.text || '')}</span></div>
  `).join('') : '<div class="empty">这节课还没有提取到重点句。</div>';
  const tasks = data.tasks || [];
  $('taskBox').innerHTML = tasks.length ? `
    <div class="card-head" style="margin-top:18px"><div><h3>任务清单</h3><p>作业与随堂任务；是否发布由老师决定。</p></div></div>
    ${tasks.map((t) => `<div class="session-line"><span class="tag ${t.kind === 'homework' ? 'orange' : 'blue'}">${esc(kindLabel(t.kind))}</span><b>${esc(t.text)}</b><span style="margin-left:auto">${esc(t.due || '')}</span></div>`).join('')}
  ` : '';
  const refs = data.kb_refs || [];
  $('kbBox').innerHTML = refs.length ? `
    <div class="kb-ref"><b>知识库匹配</b>${refs.map((r) => `<div style="margin-top:6px">《${esc(r.title)}》· ${esc((r.text || '').slice(0, 180))}${(r.text || '').length > 180 ? '…' : ''}</div>`).join('')}</div>
  ` : '';
}

$('btnEditSummary').onclick = () => {
  resolveTeacherToken().then((t) => {
    if (!t) return toast('只有本节课教师可以编辑');
    $('editSummaryText').value = (currentSummary || {}).summary || '';
    $('editPoints').value = ((currentSummary || {}).points || []).map((p) => `${p.time ? p.time + ' ' : ''}${p.text || ''}`).join('\n');
    $('editModal').classList.add('show');
  });
};

function kindLabel(k) {
  return { homework: '作业', quiz: '随堂任务', rollcall: '点名', exam: '考点' }[k] || '任务';
}

async function loadTranscript() {
  try {
    const d = await fetchJson(`/api/sessions/${encodeURIComponent(CODE)}/transcript`);
    transcriptRows = d.items || [];
    $('fullCount').textContent = `${transcriptRows.length} 句`;
    renderTimeline();
  } catch (e) {
    $('timeline').innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

function renderTimeline() {
  const q = ($('fullSearch').value || '').trim().toLowerCase();
  const onlyKey = $('fullKey').checked;
  const onlyReview = $('fullReview').checked;
  let rows = q ? transcriptRows.filter((r) => ((r.text || '') + (r.display || '') + (r.bullet || '')).toLowerCase().includes(q)) : transcriptRows;
  if (onlyKey) rows = rows.filter((r) => Number(r.importance || 0) >= 1);
  if (onlyReview) rows = rows.filter((r) => r.needs_review && !r.corrected);
  $('fullCount').textContent = `${rows.length} / ${transcriptRows.length} 句`;
  if (!rows.length) {
    $('timeline').innerHTML = '<div class="empty">没有匹配的句子。</div>';
    return;
  }
  const frag = document.createDocumentFragment();
  rows.slice(0, 2500).forEach((r) => {
    const row = document.createElement('div');
    row.className = 'tl-row' + ((r.importance || 0) >= 2 ? ' kp' : '');
    const text = r.redacted ? '（个人信息，已按隐私策略过滤）' : (r.display || r.text || '');
    const play = (r.audio && r.audio.url)
      ? `<button class="play-btn" data-audio="${esc(r.audio.url)}" title="听这一句的原声">▶</button>` : '';
    const conf = (r.needs_review && !r.corrected && r.conf != null)
      ? `<span class="conf-badge" title="音频偏弱或和课件热词近音，建议核对">${Math.round(r.conf * 100)}%</span>` : '';
    const fix = teacherToken ? `<button class="fix-mini" data-fix="${esc(r.id)}" title="改这一句，改动会学成热词">改</button>` : '';
    row.innerHTML = `<div class="tl-card"><span class="tl-time">${esc(r.time || fmtClock(r.t0))}</span><span class="tl-text">${markSuspect(text, r.suspect)}</span>${conf}${play}${fix}</div>`;
    frag.appendChild(row);
  });
  $('timeline').innerHTML = '';
  $('timeline').appendChild(frag);
  $('timeline').querySelectorAll('[data-audio]').forEach((b) => {
    b.onclick = (e) => { e.stopPropagation(); try { new Audio(b.dataset.audio).play(); } catch (err) {} };
  });
  $('timeline').querySelectorAll('[data-fix]').forEach((b) => {
    b.onclick = async (e) => {
      e.stopPropagation();
      const id = b.dataset.fix;
      const current = (transcriptRows.find((x) => x.id === id) || {}).text || '';
      const next = prompt('改这一句（只改错字，改动的那一小段会学成热词）', current);
      if (next === null || !next.trim() || next.trim() === current) return;
      try {
        await resolveTeacherToken();
        if (!teacherToken) throw new Error('只有本节课教师可以改字');
        const d = await fetchJson(`/api/sessions/${encodeURIComponent(CODE)}/items/${encodeURIComponent(id)}/correct?token=${encodeURIComponent(teacherToken)}`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: next.trim() }),
        });
        const row = transcriptRows.find((x) => x.id === id);
        if (row) Object.assign(row, d.item);
        toast(d.learned ? `已更正，并学会热词「${d.learned}」` : '已更正这一句');
        renderTimeline();
      } catch (err) { toast(err.message); }
    };
  });
}

function markSuspect(text, spans) {
  text = String(text || '');
  const rows = (spans || []).filter((s) => s && s.start >= 0 && s.end > s.start).slice(0, 6);
  if (!rows.length) return esc(text);
  let out = '';
  let pos = 0;
  rows.forEach((s) => {
    const a = Math.min(text.length, s.start);
    const b = Math.min(text.length, s.end);
    if (a < pos) return;
    out += esc(text.slice(pos, a));
    out += `<span class="sus" title="${s.reason === 'near_hotword' ? '和课件热词只差一个音' : '这段声音太小或含糊'}">${esc(text.slice(a, b))}</span>`;
    pos = b;
  });
  return out + esc(text.slice(pos));
}

function fmtClock(t) {
  t = Math.max(0, Math.round(Number(t) || 0));
  return `${String(Math.floor(t / 60)).padStart(2, '0')}:${String(t % 60).padStart(2, '0')}`;
}

async function loadMindmap() {
  try {
    const d = await fetchJson(`/api/sessions/${encodeURIComponent(CODE)}/mindmap?ai=1`);
    mmData = d;
    renderMindmap(d);
  } catch (e) {
    $('mindmapBox').innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

function renderMindmap(d) {
  const root = d.root && typeof d.root === 'object' ? d.root.label : (d.root || '本节课');
  $('mmCount').textContent = `${(d.branches || []).length} 个分支`;
  const branches = d.branches || [];
  if (!branches.length) {
    $('mindmapBox').innerHTML = '<div class="empty">还没有足够重点生成导图。下课后会自动生成。</div>';
    return;
  }
  $('mindmapBox').innerHTML = `
    <div class="mm-root">${esc(root)}</div>
    <div class="mm-branches">${branches.map((b) => `
      <div class="mm-branch"><h4>${esc(b.label || '分支')}</h4>
        ${(b.children || []).map((c) => `<div class="mm-child"><span class="t">${esc(c.time || '')}</span><span>${esc(c.text || '')}</span></div>`).join('')}
      </div>
    `).join('')}</div>
    ${(d.kb_refs || []).length ? `<div class="kb-ref" style="margin-top:14px"><b>知识库参考</b>${d.kb_refs.map((r) => `<div>《${esc(r.title)}》</div>`).join('')}</div>` : ''}
  `;
}

$('btnRegenerate').onclick = async () => {
  const btn = $('btnRegenerate');
  btn.disabled = true;
  btn.textContent = '生成中…';
  try {
    await resolveTeacherToken();
    if (!teacherToken) throw new Error('只有本节课的教师可以重新生成');
    await fetchJson(`/api/sessions/${encodeURIComponent(CODE)}/generate?token=${encodeURIComponent(teacherToken)}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ model: true }),
    });
    toast('已重新生成摘要与导图');
    await Promise.all([loadSummary(), loadMindmap()]);
  } catch (e) { toast(e.message); }
  btn.disabled = false;
  btn.textContent = '重新生成';
};

if (!CODE) {
  $('summaryText').textContent = '链接里缺少课程码，请从工作台重新打开。';
  $('aiTag').textContent = '参数错误';
} else {
  if (!teacherToken) resolveTeacherToken();
  else $('btnEditSummary').hidden = false;
  Promise.all([loadSummary(), loadTranscript(), loadMindmap()]).catch((e) => toast(e.message));
}
