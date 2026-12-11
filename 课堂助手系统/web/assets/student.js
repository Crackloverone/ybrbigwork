let code = U.qs('code');
let savedName = '';
try { savedName = (localStorage.getItem('classroomName') || '').trim().slice(0, 12); } catch (e) { /* 隐身模式 */ }
let name = (U.qs('name') || savedName || '').trim().slice(0, 12);
let ws = null;
let mic = null;
let recording = false;
let compact = false;
let items = [];
let glossary = {};
let todos = [];
let questions = [];
let invited = false;
let handUp = false;
let quiz = null;
let myVote = null;
let rollcall = null;
let classworks = [];
let lastItemId = null;
let lang = 'off';
let closing = null;
let calendar = null;
let calWeek = '';
let showTrans = true;
try { showTrans = localStorage.getItem('classroomTrans') !== '0'; } catch (e) { /* 隐身模式 */ }
let curTerm = null;
let everOpened = false;
let seenCount = 0;
let myMarks = new Set();
let stopReconnect = false;      // 被服务端明确拒绝（没填名/人数满/太频繁）时不要再自动重连
let liveLines = [];             // 实时字幕只保留最近三行，完整记录进入上课内容页
let ticket = U.qs('ticket') || '';

const el = (id) => document.getElementById(id);
if (code) {
  const content = el('liveContent');
  if (content) content.href = `/content?code=${encodeURIComponent(code)}`;
}

// 三行字幕的"稳定感"：一行 16–22 字、按标点断行；每行至少挂 1.2 秒，别让人眼花
const LINE_MAX = 22;
const LINE_MIN_MS = 1200;
let liveQueue = [];
let liveTimer = null;
let lastPushAt = 0;

function wrapLine(text, max = LINE_MAX) {
  text = String(text || '').trim();
  if (text.length <= max) return [text];
  const out = [];
  let rest = text;
  const marks = '。！？；：，、';
  while (rest.length > max) {
    // 先找 max 之前最后一个标点，找不到就在 max 处硬切（不从半个词中间切）
    let cut = -1;
    for (let i = max; i > Math.max(4, max - 8); i--) {
      if (marks.includes(rest[i - 1])) { cut = i; break; }
    }
    if (cut < 0) cut = max;
    out.push(rest.slice(0, cut).trim());
    rest = rest.slice(cut).trim();
  }
  if (rest) out.push(rest);
  return out;
}

function pushLive(text) {
  text = (text || '').trim();
  if (!text) return;
  if (liveLines[liveLines.length - 1] === text) return;
  const wait = LINE_MIN_MS - (Date.now() - lastPushAt);
  if (wait > 60) {
    // 上一条还没看够 1.2 秒：排队，等时间到再换行
    liveQueue.push(text);
    if (!liveTimer) liveTimer = setTimeout(flushLiveQueue, wait);
    return;
  }
  flushLiveNow(text);
}

function flushLiveQueue() {
  liveTimer = null;
  const next = liveQueue.shift();
  if (!next) return;
  flushLiveNow(next);
  if (liveQueue.length) {
    const wait = Math.max(0, LINE_MIN_MS - (Date.now() - lastPushAt));
    liveTimer = setTimeout(flushLiveQueue, wait);
  }
}

function flushLiveNow(text) {
  lastPushAt = Date.now();
  const parts = wrapLine(text.slice(0, 160));
  parts.forEach((p) => {
    liveLines.push(p);
  });
  if (liveLines.length > 3) liveLines = liveLines.slice(-3);
  renderLive('');
}

function renderLive(partial) {
  const box = el('live3');
  if (!box) return;
  if (!liveLines.length && !partial) {
    box.innerHTML = '<div class="live3-row muted">等待老师开讲…</div><div class="live3-row muted"></div><div class="live3-row muted"></div>';
    return;
  }
  let lines;
  if (partial) {
    lines = [liveLines[liveLines.length - 2] || '', liveLines[liveLines.length - 1] || '', partial];
  } else {
    lines = liveLines.slice(-3);
  }
  while (lines.length < 3) lines.unshift('');
  box.innerHTML = lines.map((t, i) => {
    const cls = 'live3-row' + (i === 2 && partial ? ' now' : '') + (t ? '' : ' muted');
    return `<div class="${cls}">${t ? U.esc(t) : '&nbsp;'}</div>`;
  }).join('');
}

function renderLiveParts(committed, tail, full) {
  const box = el('live3');
  if (!box) return;
  if (!full) { renderLive(''); return; }
  const lines = liveLines.slice(-2);
  while (lines.length < 2) lines.unshift('');
  const head = committed || '';
  const rest = tail === undefined ? String(full).slice(head.length) : tail;
  // 当前这句也按标点折成多行，长句不会挤成一行小字
  const rows = wrapLine(full, LINE_MAX);
  const headLen = head.length;
  let acc = 0;
  const html = rows.map((r, i) => {
    const start = acc;
    acc += r.length;
    if (headLen <= start) return `<div class="live3-row tail-row">${U.esc(r)}</div>`;
    if (headLen >= acc) return `<div class="live3-row">${U.esc(r)}</div>`;
    const k = headLen - start;
    return `<div class="live3-row">${U.esc(r.slice(0, k))}<span class="tail">${U.esc(r.slice(k))}</span></div>`;
  });
  const keep = Math.max(0, 2 - (rows.length - 1));
  box.innerHTML = lines.slice(0, keep).map((t) => `<div class="live3-row${t ? '' : ' muted'}">${t ? U.esc(t) : '&nbsp;'}</div>`).join('')
    + html.map((h) => (h.includes('tail-row') ? h.replace('live3-row', 'live3-row muted') : h)).join('');
}

if (!code || (!name && !ticket)) {
  el('joinMask').classList.add('show');
  if (code) el('joinCode').value = code;
  if (name) el('joinName').value = name;
}
if (new URLSearchParams(location.search).get('err') === 'nocode') {
  el('joinErr').textContent = '这个课程码对应的课堂不存在了（老师可能已经删掉，或码抄错了一位），请让老师再给一个码。';
  el('joinErr').style.display = '';
}
el('joinCode').onkeydown = (e) => { if (e.key === 'Enter') el('joinGo').click(); };
el('joinGo').onclick = async () => {
  const c = el('joinCode').value.trim();
  const n = el('joinName').value.trim();
  const box = el('joinErr');
  box.style.display = 'none';
  if (!/^\d{4}$/.test(c)) {
    box.textContent = '课程码是 4 位数字，请照老师屏幕右上角抄一遍。';
    box.style.display = '';
    el('joinCode').focus();
    return;
  }
  if (!n) {
    box.textContent = '请填一下名字：老师的花名册和考勤要按名字认人，不能留空。';
    box.style.display = '';
    el('joinName').focus();
    return;
  }
  try { localStorage.setItem('classroomName', n); } catch (e) { /* 隐身模式就算了 */ }
  const btn = el('joinGo');
  btn.disabled = true;
  btn.textContent = '进入中…';
  try {
    const res = await fetch(`/api/sessions/${c}`);
    if (res.status === 404) throw new Error('这个课程码还没有对应的课堂，可能是老师还没开始，或者抄错了一位。');
    if (!res.ok) throw new Error(`服务器返回 ${res.status}`);
    location.replace(`/student?code=${c}&name=${encodeURIComponent(n)}`);
  } catch (e) {
    box.textContent = e.message.startsWith('这个课程码') || e.message.startsWith('服务器返回')
      ? e.message
      : '连不上服务，请确认老师的启动窗口还开着（黑窗口别关），再试一次。';
    box.style.display = '';
    btn.disabled = false;
    btn.textContent = '进入课堂';
  }
};

function connect() {
  if (!code || !name) return;
  loadMarks();
  ws = new WebSocket(`${U.wsBase()}/ws/student/${code}?name=${encodeURIComponent(name)}${ticket ? `&ticket=${encodeURIComponent(ticket)}` : ''}`);
  ws.onopen = () => {
    setLive(true);
    if (everOpened) window.__reconnect = true;
    everOpened = true;
  };
  ws.onclose = (ev) => {
    setLive(false);
    // 4404 = 课程码在服务端不存在（老师已结束、服务重启过，或码抄错）：不要无限重连
    if (ev && ev.code === 4404) {
      location.replace('/student?err=nocode');
      return;
    }
    // 4400 = 没填名字；4429 = 加入太频繁 / 课堂人数满：都是"再连也没用"，要说清原因
    if (ev && ev.code === 4400) {
      el('joinMask').classList.add('show');
      return;
    }
    if (ev && ev.code === 4429) {
      showBubble(ev.reason || '加入被挡下了：这堂课在线人数已满或操作太频繁，请稍后再试。');
      return;
    }
    if (stopReconnect) return;
    setTimeout(() => { if (code && name) connect(); }, 3000);
  };
  ws.onmessage = (ev) => handle(JSON.parse(ev.data));
}

function setLive(on) {
  const pill = el('livePill');
  pill.textContent = on ? '已连接' : '连接断开，重连中';
  pill.className = 'pill ' + (on ? 'on live' : '');
}

function showEnded(on) {
  const bar = el('endedBar');
  if (!bar) return;
  bar.hidden = !on;
  if (on && code) {
    el('endedReview').href = `/review?code=${encodeURIComponent(code)}&name=${encodeURIComponent(name)}`;
  }
}

let focusMode = false;
function toggleFocus() {
  focusMode = !focusMode;
  document.body.classList.toggle('focus-mode', focusMode);
  el('btnFocus').textContent = focusMode ? '退出专注' : '专注模式';
  el('btnFocus').classList.toggle('on', focusMode);
}
if (el('btnFocus')) el('btnFocus').onclick = toggleFocus;
if (U.qs('focus') === '1') toggleFocus();

function handle(msg) {
  switch (msg.type) {
    case 'join_error':
      // 服务端拒绝加入：说清原因，别让学生对着"重连中"干等
      stopReconnect = true;
      setLive(false);
      if (msg.code === 'nocode') { location.replace('/student?err=nocode'); break; }
      if (msg.code === 'name_required') {
        el('joinMask').classList.add('show');
        el('joinErr').textContent = msg.message || '请先填写姓名。';
        el('joinErr').style.display = '';
        break;
      }
      if (msg.code === 'class_ticket') {
        showBubble(msg.message || '请从班级工作台进入这节课。');
        setTimeout(() => { location.href = '/portal'; }, 1600);
        break;
      }
      showBubble(msg.message || '加入被挡下了，请稍后再试。');
      break;
    case 'init':
      el('className').textContent = msg.snapshot.title;
      setLive(true);
      reset();
      (msg.items || []).forEach((i) => addItem(i, { scroll: false }));
      glossary = msg.glossary || {};
      todos = msg.todos || [];
      questions = msg.questions || [];
      (msg.wall || []).forEach(addWall);
      (msg.announces || []).forEach(showAnnounce);
      if (msg.snapshot) showEnded(msg.snapshot.status === 'ended');
      if (msg.roster) renderPeers(msg.roster);
      if (msg.slide) renderSlide(msg.slide);
      if (msg.quiz) renderQuiz(msg.quiz, 'init');
      if (msg.digest) renderDigest(msg.digest);
      if (msg.recording === false) setRecordPill(false);
      classworks = msg.classworks || [];
      if (classworks.length) renderClasswork(classworks[classworks.length - 1]);
      rollcall = msg.rollcall || null;
      lang = msg.lang || (msg.snapshot && msg.snapshot.lang) || 'off';
      setTransButton();
      refreshTranslations();
      closing = msg.closing || (msg.snapshot && msg.snapshot.closing) || null;
      if (closing) renderClosing(closing);
      renderRollcall();
      if (msg.snapshot && msg.snapshot.session_type === 'exam') {
        showBubble('考试模式：按老师发布的考试任务作答，倒计时结束会自动交卷。');
      }
      el('clockText').textContent = `课堂 ${U.fmtClock((msg.snapshot && msg.snapshot.clock) || 0)}`;
      renderSide();
      ensureTip();
      if (window.__reconnect) {
        window.__reconnect = false;
        showBubble(`连接恢复，已补回 ${items.length} 条字幕，一条没丢。`);
      }
      break;
    case 'lang':
      lang = msg.lang || 'off';
      setTransButton();
      refreshTranslations();
      if (lang !== 'off') showBubble(`老师开启了${lang === 'en' ? '英文' : '日文'}字幕，译文会出现在原文下方。`);
      break;
    case 'item_translation': {
      const item = items.find((i) => i.id === msg.id);
      if (!item) break;
      item.translations = item.translations || {};
      item.translations[msg.lang] = msg.text;
      updateItemTrans(item);
      break;
    }
    case 'closing':
      closing = msg.closing || null;
      if (closing) renderClosing(closing);
      break;
    case 'roster':
      renderPeers(msg);
      break;
    case 'quiz':
      if (msg.action === 'open') myVote = null;
      renderQuiz(msg.quiz, msg.action);
      break;
    case 'slide':
      renderSlide(msg.slide);
      break;
    case 'homework':
      todos.push({ kind: 'homework', text: msg.item.text, due: msg.item.due,
                   anchor: msg.item.anchor || '', due_date: msg.item.due_date || '' });
      renderSide();
      showBubble('老师布置了作业：' + msg.item.text);
      break;
    case 'classwork':
      classworks.push(msg.item);
      renderClasswork(msg.item);
      showBubble('随堂任务：' + msg.item.text);
      break;
    case 'rollcall':
      rollcall = msg.rollcall;
      renderRollcall();
      if (rollcall && rollcall.state === 'open' && rollcall.mine
          && rollcall.mine.target && !rollcall.mine.checked) {
        showBubble('老师点名了，点下面「我到了」就算签到。');
      }
      break;
    case 'checkin_ack':
      rollcall = msg.rollcall || rollcall;
      renderRollcall();
      showBubble(`已签到${msg.name ? '：' + msg.name : ''}`);
      break;
    case 'announce':
      showAnnounce(msg.item);
      break;
    case 'wall':
      if (msg.action === 'add') addWall(msg.item);
      if (msg.action === 'resolve') markWallDone(msg.id);
      break;
    case 'invited':
      invited = !!msg.on;
      applyDock();
      showBubble(invited
        ? '老师请你发言。按住下面的按钮说，内容会以「同学发言」同步到全班字幕。'
        : '发言结束，已回到低声提问模式。');
      break;
    case 'partial':
      // 已提交的前缀正常显示，尾巴浅色：等它稳定，字就不会来回跳
      el('partial').innerHTML = U.esc(msg.committed || '')
        + `<span class="tail">${U.esc(msg.tail === undefined ? (msg.text || '') : msg.tail)}</span>`;
      renderLiveParts(msg.committed, msg.tail, msg.text);
      break;
    case 'ui':
      if (msg.action === 'font_up') {
        document.body.classList.add('font-up');
        showBubble('老师把字幕放大了一档。');
      }
      break;
    case 'item':
      el('partial').textContent = '';
      addItem(msg.item);
      appendToFull(msg.item);
      renderLive('');
      break;
    case 'clock':
      el('clockText').textContent = `课堂 ${U.fmtClock(msg.clock)}`;
      break;
    case 'status':
      if (msg.ended) {
        el('livePill').textContent = '已下课';
        el('livePill').className = 'pill';
        showEnded(true);
        if (closing) renderClosing(closing);
        break;
      }
      el('livePill').textContent = msg.live ? '老师正在讲' : '课堂暂停';
      el('livePill').className = 'pill ' + (msg.live ? 'on live' : '');
      if (msg.rehearsal) el('livePill').textContent = '演练中';
      break;
    case 'answer':
      showBubble(msg.text, msg.anchor);
      if (msg.todos) { todos = msg.todos; renderSide(); }
      break;
    case 'mode':
      compact = true;
      el('btnMode').textContent = '看全部';
      el('modePill').textContent = '精简模式';
      rerender();
      break;
    case 'digest':
      renderDigest(msg);
      break;
    case 'term': {
      const t = msg.term;
      if (t && t.term) {
        glossary[t.term] = t;
        renderSide();
      }
      break;
    }
    case 'record':
      setRecordPill(!!msg.on);
      showBubble(msg.on ? '老师恢复记录了。' : '老师暂停记录：这一段只显示，不写进笔记。');
      break;
    case 'item_update':
      updateItem(msg.item);
      appendToFull(msg.item);
      break;
    case 'feedback_ack':
      markFeedback(msg.kind);
      break;
    case 'sync_state':
      reset();
      (msg.items || []).forEach((i) => addItem(i, { scroll: false }));
      glossary = msg.glossary || {};
      todos = msg.todos || [];
      questions = msg.questions || [];
      if (msg.digest) renderDigest(msg.digest);
      if (msg.recording === false) setRecordPill(false);
      classworks = msg.classworks || [];
      if (classworks.length) renderClasswork(classworks[classworks.length - 1]);
      rollcall = msg.rollcall || null;
      lang = msg.lang || (msg.snapshot && msg.snapshot.lang) || 'off';
      setTransButton();
      refreshTranslations();
      closing = msg.closing || (msg.snapshot && msg.snapshot.closing) || null;
      if (closing) renderClosing(closing);
      renderRollcall();
      renderSide();
      ensureTip();
      break;
  }
}

function reset() {
  items = [];
  liveLines = [];
  el('items').innerHTML = '';
  renderLive('');
}

function ensureTip() {
  if (!items.length) {
    el('items').innerHTML = '<div class="empty" id="emptyTip">等待老师开讲。每一条要点都会带时间和类型，点一下可以展开原话。</div>';
  }
}

// -------------------------------------------------------------- 条目
function addItem(item, opt) {
  const opts = opt || {};
  if (!item || !item.id) return;
  const idx = items.findIndex((i) => i.id === item.id);
  let isNew = false;
  if (idx >= 0) {
    if (!opts.force) return;
    items[idx] = item;
  } else {
    items.push(item);
    isNew = true;
  }
  if (isNew) pushLive(item.display || item.bullet || item.text || '');
  if (item.importance === 0) return;          // 口语碎片不给学生看
  if (compact && item.importance < 2) return;

  const tip = el('emptyTip');
  if (tip) tip.remove();
  const oldNode = el('items').querySelector(`.item[data-id="${item.id}"]`);
  if (oldNode) oldNode.remove();

  const node = document.createElement('div');
  node.className = `item imp${item.importance}`;
  node.dataset.id = item.id;
  const spk = item.speaker === '生' ? '<span class="tag spk">同学</span>'
    : (item.speaker === '他' ? '<span class="tag warn">可能不是老师</span>' : '<span class="tag spk">老师</span>');
  const red = item.redacted ? '<span class="tag red">已过滤</span>' : '';
  const eph = item.ephemeral ? '<span class="tag">临时·不入档</span>' : '';
  const fix = item.corrected ? '<span class="tag ok">老师已校正</span>' : '';
  const bind = item.bind
    ? `<span class="tag bind" title="${U.esc(item.bind.point || '')}">${item.bind.index}-${item.bind.no + 1} ${U.esc(item.bind.point || '')}</span>` : '';
  const body = item.redacted ? '（这句涉及个人信息，已按隐私策略过滤）' : (item.bullet || item.display);
  const trText = translationText(item);
  const star = `<button class="star${myMarks.has(item.id) ? ' on' : ''}" data-mark="${item.id}" title="收藏这一句，复习时单独看">★</button>`;
  const ask = item.redacted ? '' : `<button class="ask" data-ask="${item.id}" title="这句话什么意思？点一下给你讲清楚">讲</button>`;
  const play = (item.audio && item.audio.url)
    ? `<button class="ask" data-play="${U.esc(item.audio.url)}" title="听老师原话">▶</button>` : '';
  node.innerHTML = `
    <div class="head">${spk}<span>${item.time}</span><span>${U.kindLabel(item.kinds)}</span>${bind}${fix}${eph}${red}<span class="acts">${play}${ask}${star}</span></div>
    <div class="body">${U.esc(body)}</div>
    ${trText ? `<div class="trans">${U.esc(trText)}</div>` : ''}
    <div class="full">${U.esc(item.display)}</div>`;
  node.onclick = () => node.classList.toggle('show-full');
  const playBtn = node.querySelector('[data-play]');
  if (playBtn) playBtn.onclick = (e) => {
    e.stopPropagation();
    try { new Audio(playBtn.dataset.play).play(); } catch (err) { /* 没录音就静默 */ }
  };
  const askBtn = node.querySelector('.ask');
  if (askBtn) askBtn.onclick = (e) => {
    e.stopPropagation();
    explainItem(item.id);
  };
  const starBtn = node.querySelector('.star');
  if (starBtn) starBtn.onclick = (e) => {
    e.stopPropagation();
    toggleMark(item.id, starBtn);
  };
  el('items').appendChild(node);
  // 只对"看得见的这一句"记锚点：口语碎片不给学生看，也不该成为反馈对象
  if (item.importance >= 1) {
    lastItemId = item.id;
    if (item.t1) el('clockText').textContent = `课堂 ${U.fmtClock(item.t1)}`;
  }

  if (item.new_terms && item.new_terms.length) {
    item.new_terms.forEach((t) => { if (t && t.term) glossary[t.term] = t; });
    renderSide();
  }

  if (opts.scroll === false) return;
  // 只在"人已经在底部"时才自动滚：低头看前面内容时被硬拽回最新一句会很难受
  const nearBottom = window.innerHeight + window.scrollY >= document.body.scrollHeight - 200;
  if (nearBottom) node.scrollIntoView({ behavior: 'smooth', block: 'center' });
  updateBackLive();
}

function rerender() {
  const keep = items.slice();
  el('items').innerHTML = '';
  items = [];
  keep.forEach((i) => addItem(i, { scroll: false }));
  renderSide();
}

function translationText(item) {
  if (!showTrans || lang === 'off') return '';
  return (item.translations && item.translations[lang]) || '';
}

function updateItemTrans(item) {
  const node = el('items').querySelector(`.item[data-id="${item.id}"]`);
  if (!node) return;
  const text = translationText(item);
  let tr = node.querySelector('.trans');
  if (!text) { if (tr) tr.remove(); return; }
  if (!tr) {
    tr = document.createElement('div');
    tr.className = 'trans';
    const body = node.querySelector('.body');
    if (body) body.after(tr); else node.appendChild(tr);
  }
  tr.textContent = text;
}

function refreshTranslations() {
  items.forEach(updateItemTrans);
}

function setTransButton() {
  const b = el('btnTrans');
  if (!b) return;
  b.style.display = lang === 'off' ? 'none' : '';
  b.textContent = showTrans ? '译文 开' : '译文 关';
  b.classList.toggle('on', showTrans);
}

async function jumpToItem(id, fallback) {
  if (!id) {
    showBubble('这条任务没有关联原句，可能是老师手动补录的。');
    return;
  }
  let item = items.find((i) => i.id === id);
  if (!item) {
    try {
      const r = await fetch(`/api/sessions/${code}/item/${encodeURIComponent(id)}`);
      if (!r.ok) throw new Error('这句已经不在课堂里了');
      item = await r.json();
      addItem(item, { scroll: false });
    } catch (e) {
      showBubble(e.message);
      return;
    }
  }
  const node = el('items').querySelector(`.item[data-id="${id}"]`);
  if (node) {
    node.scrollIntoView({ behavior: 'smooth', block: 'center' });
    node.classList.remove('hl-item');
    void node.offsetWidth;
    node.classList.add('hl-item');
    setTimeout(() => node.classList.remove('hl-item'), 2200);
  } else if (fallback) {
    showBubble(`没找到原句，任务正文是：${fallback}`);
  }
}

function renderClosing(c) {
  if (!c) return;
  closing = c;
  el('closeCard').hidden = false;
  el('closeSummary').textContent = c.summary || '这一节没有形成明确重点，建议看全文回放。';
  const tasks = c.tasks || [];
  el('closeTasks').innerHTML = tasks.length
    ? tasks.map((t) => {
      const label = { homework: '作业', quiz: '随堂任务', rollcall: '点名' }[t.kind] || '任务';
      return `<div class="close-task">
        <div class="ct-top"><span class="tag kind-${U.esc(t.kind)}">${label}</span>
        ${t.anchor ? `<button class="ghost tiny" data-jump="${U.esc(t.anchor)}">回放</button>` : ''}</div>
        <div>${U.esc(t.text || '')}${t.due ? ` · 截止 ${U.esc(t.due)}` : ''}</div>
      </div>`;
    }).join('')
    : '<div class="empty">这一节没有发布作业或随堂任务。</div>';
  el('closeTasks').querySelectorAll('[data-jump]').forEach((b) => {
    b.onclick = () => jumpToItem(b.dataset.jump, '');
  });
  const att = c.attendance || {};
  el('closeMeta').textContent = `${c.date || ''} · 已到 ${att.checked || 0}/${att.total || 0} 人`;
  el('closeDl').href = `/api/sessions/${code}/closing?fmt=md`;
  el('closeDl').setAttribute('download', `结课纪要-${code}.md`);
}

function localISO(d) {
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function calMove(delta) {
  const base = new Date((calendar && calendar.week_start ? calendar.week_start : localISO(new Date())) + 'T00:00:00');
  base.setDate(base.getDate() + delta);
  calWeek = localISO(base);
  loadCalendar(calWeek);
}

function calItemHtml(e) {
  const label = { homework: '作业', quiz: '小测', rollcall: '点名' }[e.kind] || '任务';
  const due = e.due || (e.due_date ? e.due_date.slice(5) : '');
  return `<button class="cal-item ${U.esc(e.status)} ${U.esc(e.kind)}" data-anchor="${U.esc(e.anchor || '')}">
    <div class="ci-top"><span class="ci-kind">${label}</span><span class="ci-status">${e.status === 'pending' ? '待确认' : ''}</span></div>
    <div>${U.esc((e.text || e.title || '').slice(0, 42))}</div>
    ${due ? `<div class="ci-status">截止 ${U.esc(due)}</div>` : ''}
  </button>`;
}

function renderCalendar(d) {
  calendar = d;
  calWeek = d.week_start || '';
  el('calRange').textContent = `${d.week_start.slice(5).replace('-', '/')} — ${d.week_end.slice(5).replace('-', '/')}`;
  const counts = d.counts || {};
  el('calCount').textContent = `共 ${counts.total || 0} 条 · 待定 ${counts.undated || 0}`;
  el('calGrid').innerHTML = (d.days || []).map((day) => `
    <div class="cal-day${day.today ? ' today' : ''}">
      <div class="cal-day-head"><b>${day.weekday}</b><span>${day.label}${day.today ? ' · 今天' : ''}</span></div>
      ${day.items.length ? day.items.map(calItemHtml).join('') : '<div class="cal-empty">—</div>'}
    </div>`).join('');
  el('calUndated').innerHTML = (d.upcoming && d.upcoming.length
    ? `<b>未来任务</b>${d.upcoming.map(calItemHtml).join('')}` : '')
    + (d.undated && d.undated.length ? `<b>待定日期</b>${d.undated.map(calItemHtml).join('')}` : '');
}

function loadCalendar(week) {
  if (!code) return;
  const q = week ? `?week=${encodeURIComponent(week)}` : '';
  fetch(`/api/sessions/${code}/calendar${q}`)
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
    .then(renderCalendar)
    .catch((e) => { el('calGrid').innerHTML = `<div class="empty">读不到任务日历：${U.esc(e.message)}</div>`; });
}

// -------------------------------------------------------------- 侧栏
function renderSide() {
  el('todos').innerHTML = todos.length
    ? todos.map((t) => `<div class="mini-row"><span>${t.kind === 'exam' ? '考点' : '作业'}</span><b style="font-size:12px;font-weight:500">${U.esc(t.text)}</b>${t.anchor ? `<button class="ghost tiny" data-todo-jump="${U.esc(t.anchor)}">回放</button>` : ''}</div>`).join('')
    : '<div class="empty">暂无</div>';
  el('todos').querySelectorAll('[data-todo-jump]').forEach((b) => {
    b.onclick = () => jumpToItem(b.dataset.todoJump, '');
  });

  const terms = Object.values(glossary);
  el('terms').innerHTML = terms.length
    ? terms.slice(0, 10).map((g) => `<div class="mini-row term" data-term="${U.esc(g.term)}"><span>${U.esc(g.term)}</span><b style="font-size:12px;font-weight:500">${g.count} 次 ›</b></div>`).join('')
    : '<div class="empty">暂无</div>';
  el('terms').querySelectorAll('.term').forEach((row) => {
    row.onclick = () => openTerm(glossary[row.dataset.term]);
  });

  el('questions').innerHTML = questions.length
    ? questions.slice(-8).reverse().map((q) => `<div class="mini-row"><span>${U.fmtClock(q.t)}</span><b style="font-size:12px;font-weight:500">${U.esc(q.text)}</b></div>`).join('')
    : '<div class="empty">按住说话，说“标记一下”即可收藏当前这句。</div>';
}

// -------------------------------------------------------------- 术语解释 / 摘要 / 反馈
function openTerm(g) {
  if (!g) return;
  curTerm = g;
  el('termTitle').textContent = g.term;
  el('termMeta').textContent = `第 ${U.fmtClock(g.first_t || 0)} 首现 · 讲过 ${g.count || 1} 次`;
  el('termBody').textContent = g.definition || g.evidence || '老师只提到过这个词，还没给定义。';
  el('termMask').classList.add('show');
}

function renderDigest(d) {
  if (!d || !d.text) return;
  el('digestBar').style.display = '';
  el('digestText').textContent = d.text;
}

// -------------------------------------------------------------- 逐句解释
// 点某一条的"讲"：只回给本人，不进板书，也不发给老师看内容
async function explainItem(id) {
  if (!code) return;
  try {
    const res = await fetch(`/api/sessions/${code}/explain?item=${encodeURIComponent(id)}`);
    if (res.status === 404) throw new Error('这一句已经不在课堂里了，可能老师删掉了这一段。');
    if (!res.ok) throw new Error(`服务器返回 ${res.status}`);
    renderExplain(await res.json());
  } catch (e) {
    showBubble(e.message && e.message.length < 60 ? e.message : '解释暂时取不到，稍后再点一次。');
  }
}

function renderExplain(d) {
  const parts = [];
  if (d.summary) parts.push(`<p class="exp-sum">${U.esc(d.summary)}</p>`);
  if (d.headline) parts.push(`<div class="exp-quote">${U.esc(d.headline)}</div>`);

  if (d.terms && d.terms.length) {
    parts.push('<h5>涉及的术语</h5>');
    d.terms.forEach((t) => {
      const def = t.definition || t.evidence || '老师只提到过这个词，还没给定义。';
      parts.push(`<div class="exp-term"><b>${U.esc(t.term)}</b><span>${U.esc(def)}</span><em>第 ${U.esc(t.time)} 首现</em></div>`);
    });
  }
  if (d.bind) {
    parts.push('<h5>课件位置</h5>');
    parts.push(`<div class="exp-ctx"><span>第${d.bind.index}页</span><b>第 ${d.bind.no} 点 ${U.esc(d.bind.point || d.bind.title || '')}</b></div>`);
  }
  if (d.context && (d.context.before || d.context.after)) {
    parts.push('<h5>前后文</h5>');
    if (d.context.before) parts.push(`<div class="exp-ctx" data-anchor="${d.context.before.id}"><span>前 ${U.esc(d.context.before.time)}</span><b>${U.esc(d.context.before.text)}</b></div>`);
    if (d.context.after) parts.push(`<div class="exp-ctx" data-anchor="${d.context.after.id}"><span>后 ${U.esc(d.context.after.time)}</span><b>${U.esc(d.context.after.text)}</b></div>`);
  }
  if (d.related && d.related.length) {
    parts.push('<h5>同一主题还讲过</h5>');
    d.related.forEach((r) => {
      parts.push(`<div class="exp-ctx" data-anchor="${r.id}"><span>${U.esc(r.time)}</span><b>${U.esc(r.text)}</b></div>`);
    });
  }
  if (d.hint) parts.push(`<p class="exp-hint">${U.esc(d.hint)}</p>`);

  el('expTitle').textContent = `第 ${d.item ? d.item.time : ''} · 这句在讲什么`;
  el('expBody').innerHTML = parts.join('');
  el('expBody').querySelectorAll('[data-anchor]').forEach((row) => {
    row.onclick = () => {
      el('expMask').classList.remove('show');
      jumpTo(row.dataset.anchor);
    };
  });
  el('expJump').onclick = () => {
    el('expMask').classList.remove('show');
    if (d.item && d.item.id) jumpTo(d.item.id);
  };
  el('expConfused').onclick = () => {
    if (ws && ws.readyState === 1 && d.item) {
      ws.send(JSON.stringify({ type: 'feedback', kind: 'confused', id: d.item.id }));
      showBubble('已告诉老师：这一句没懂。');
    }
    el('expMask').classList.remove('show');
  };
  el('expMask').classList.add('show');
}

el('expClose').onclick = () => el('expMask').classList.remove('show');

function setRecordPill(on) {
  el('recPill').style.display = on ? 'none' : '';
}

function markFeedback(kind) {
  document.querySelectorAll('#fbBar .fb').forEach((b) => {
    b.classList.toggle('on', b.dataset.k === kind);
  });
  el('fbHint').textContent = {
    understood: '已告诉老师：这段懂了',
    confused: '已告诉老师：这段没懂，老师会看到热度',
    repeat: '已告诉老师：想再听一遍',
  }[kind] || '已发给老师';
}

function updateItem(item) {
  if (!item || !item.id) return;
  addItem(item, { scroll: false, force: true });
  const node = el('items').querySelector(`.item[data-id="${item.id}"]`);
  if (node && item.corrected) {
    node.style.outline = '2px solid #16a34a';
    setTimeout(() => { node.style.outline = ''; }, 1500);
  }
}

// -------------------------------------------------------------- 我的收藏 / 复习
async function loadMarks() {
  if (!code) return;
  try {
    const res = await fetch(`/api/sessions/${code}/marks?name=${encodeURIComponent(name)}`);
    if (!res.ok) return;
    const d = await res.json();
    myMarks = new Set(d.ids || []);
    document.querySelectorAll('.star').forEach((b) => {
      b.classList.toggle('on', myMarks.has(b.dataset.mark));
    });
  } catch (e) { /* 收藏是加分项，失败不影响看字幕 */ }
}

async function toggleMark(id, btn) {
  const on = !myMarks.has(id);
  try {
    const res = await fetch(`/api/sessions/${code}/marks`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, id, on }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.detail || '收藏失败');
    myMarks = new Set(d.ids || []);
    btn.classList.toggle('on', myMarks.has(id));
    if (myMarks.has(id)) el('fbHint').textContent = '已收藏，复习时在「我的收藏」里';
    else el('fbHint').textContent = '已取消收藏';
  } catch (e) {
    el('fbHint').textContent = '收藏没成功，检查一下连接';
  }
}

el('btnReview').onclick = () => {
  if (!code) { location.href = '/review'; return; }
  const q = new URLSearchParams({ code });
  if (name && name !== '同学') q.set('name', name);
  window.open(`/review?${q.toString()}`, '_blank');
};

// -------------------------------------------------------------- 回到最新
function updateBackLive() {
  const nearBottom = window.innerHeight + window.scrollY >= document.body.scrollHeight - 320;
  const box = el('btnBackLive');
  if (box) box.hidden = nearBottom;
}
window.addEventListener('scroll', updateBackLive, { passive: true });
el('btnBackLive').onclick = () => {
  const last = [...el('items').querySelectorAll('.item')].pop();
  if (last) last.scrollIntoView({ behavior: 'smooth', block: 'center' });
  updateBackLive();
};

// -------------------------------------------------------------- 整节课全文
let fullRows = [];
let fullOnlyKey = false;

function toRow(i) {
  return {
    id: i.id, time: i.time || '', t: i.t0 || 0, speaker: i.speaker || '师',
    importance: i.importance || 0, text: i.display || i.text || '',
    bind: i.bind || null, corrected: !!i.corrected, redacted: !!i.redacted,
    ephemeral: !!i.ephemeral,
  };
}

function fullRowHtml(r) {
  // 全文只给字，不给时间、标签：要查时间就回单条目/60 秒回看
  return `<div class="t-line imp${r.importance}">${U.esc(r.text)}</div>`;
}

function renderFull() {
  const q = el('fullSearch').value.trim();
  let rows = fullRows;
  if (fullOnlyKey) rows = rows.filter((r) => r.importance >= 2);
  if (q) rows = rows.filter((r) => r.text.includes(q));
  el('fullCount').textContent = (q || fullOnlyKey)
    ? `筛出 ${rows.length} 句 / 共 ${fullRows.length} 句`
    : `共 ${fullRows.length} 句`;
  if (!rows.length) {
    el('fullList').innerHTML = `<div class="empty">${q ? '没有匹配的句子，换个词试试。' : '这节课还没有内容，老师开讲后会自动出现。'}</div>`;
    return;
  }
  el('fullList').innerHTML = rows.map(fullRowHtml).join('');
}

async function openFull() {
  el('fullMask').classList.add('show');
  el('fullList').innerHTML = '<div class="empty">还在加载…</div>';
  try {
    const res = await fetch(`/api/sessions/${code}/transcript`);
    const d = await res.json();
    fullRows = d.items || [];
    el('fullMeta').textContent = `共 ${d.count} 句 · ${U.fmtClock(d.clock || 0)}`;
    renderFull();
  } catch (e) {
    el('fullList').innerHTML = '<div class="empty">加载失败，检查一下网络再打开。</div>';
  }
}

el('btnFull').onclick = openFull;
el('btnTrans').onclick = () => {
  showTrans = !showTrans;
  try { localStorage.setItem('classroomTrans', showTrans ? '1' : '0'); } catch (e) { /* 隐身模式 */ }
  setTransButton();
  refreshTranslations();
};
el('btnCalendar').onclick = () => {
  el('calMask').classList.add('show');
  loadCalendar(calWeek);
};
el('calClose').onclick = () => el('calMask').classList.remove('show');
el('calPrev').onclick = () => calMove(-7);
el('calNext').onclick = () => calMove(7);
el('calNow').onclick = () => { calWeek = ''; loadCalendar(''); };
el('calGrid').addEventListener('click', (e) => {
  const b = e.target.closest('.cal-item');
  if (b && b.dataset.anchor) {
    el('calMask').classList.remove('show');
    jumpToItem(b.dataset.anchor, '');
  }
});
el('calUndated').addEventListener('click', (e) => {
  const b = e.target.closest('.cal-item');
  if (b && b.dataset.anchor) {
    el('calMask').classList.remove('show');
    jumpToItem(b.dataset.anchor, '');
  }
});
el('btnMind').onclick = () => {
  if (!code) { location.href = '/mindmap'; return; }
  window.open(`/mindmap?code=${encodeURIComponent(code)}`, '_blank');
};
el('fullClose').onclick = () => el('fullMask').classList.remove('show');
el('fullSearch').oninput = renderFull;
el('fullOnly').onclick = () => {
  fullOnlyKey = !fullOnlyKey;
  el('fullOnly').classList.toggle('on', fullOnlyKey);
  el('fullOnly').textContent = fullOnlyKey ? '看全部' : '只看重点';
  renderFull();
};
el('fullDl').onclick = () => {
  const a = document.createElement('a');
  a.href = `/api/sessions/${code}/transcript?fmt=txt`;
  a.download = `课堂全文-${code}.txt`;
  a.click();
};

// 边听边记：面板开着的时候，新句子要自己接上，不用关掉重开
function appendToFull(item) {
  const row = toRow(item);
  const idx = fullRows.findIndex((r) => r.id === row.id);
  if (idx >= 0) fullRows[idx] = row; else fullRows.push(row);
  if (el('fullMask').classList.contains('show')) renderFull();
}

// -------------------------------------------------------------- 回看 60 秒
async function openTail() {
  el('tailMask').classList.add('show');
  el('tailList').innerHTML = '<div class="empty">还在加载…</div>';
  try {
    const res = await fetch(`/api/sessions/${code}/tail?seconds=60`);
    const d = await res.json();
    const rows = (d.items || []).filter((i) => i.importance >= 1);
    if (!rows.length) {
      el('tailList').innerHTML = '<div class="empty">最近 60 秒还没有可回看的内容。</div>';
      return;
    }
    el('tailList').innerHTML = rows.map((i) => `
      <div class="tail-item" data-id="${i.id}">
        <span>${i.time}</span><b>${U.esc(i.redacted ? '（个人信息，已过滤）' : (i.bullet || i.text))}</b>
      </div>`).join('');
    el('tailList').querySelectorAll('.tail-item').forEach((row) => {
      row.onclick = () => {
        el('tailMask').classList.remove('show');
        jumpTo(row.dataset.id);
      };
    });
  } catch (e) {
    el('tailList').innerHTML = '<div class="empty">网络断了，稍后再试。</div>';
  }
}

function jumpTo(id) {
  const node = el('items').querySelector(`.item[data-id="${id}"]`);
  if (node) {
    node.scrollIntoView({ behavior: 'smooth', block: 'center' });
    node.style.outline = '2px solid #2563eb';
    setTimeout(() => { node.style.outline = ''; }, 1200);
    return;
  }
  const row = el('tailList').querySelector(`.tail-item[data-id="${id}"]`);
  if (row) showBubble(row.querySelector('b').textContent);
}

// -------------------------------------------------------------- 班级房间
function renderPeers(r) {
  el('classPill').textContent = `班级 ${r.online} 人`;
  el('classPill').className = 'pill ' + (r.online > 1 ? 'on' : '');
  el('peerHint').textContent = `${r.online} 人在线` + (r.hands.length ? ` · ${r.hands.length} 人举手` : '');

  const me = r.members.find((m) => m.name === name);
  if (me) {
    if (me.invited !== invited) { invited = me.invited; applyDock(); }
    handUp = me.hand;
    el('handBtn').classList.toggle('on', handUp);
    el('handBtn').textContent = handUp ? '已举手 · 取消' : '举手';
  }

  const box = el('peers');
  if (!r.members.length) { box.innerHTML = '<div class="empty">等同学进来</div>'; return; }
  box.innerHTML = '';
  r.members.forEach((m) => {
    const row = document.createElement('div');
    row.className = 'member' + (m.online ? '' : ' off') + (m.hand ? ' hand' : '') + (m.name === name ? ' me' : '');
    row.innerHTML = `<i class="dot"></i><span class="nm">${U.esc(m.name)}${m.name === name ? '（我）' : ''}</span>
      ${m.hand ? '<span class="tag hand">举手</span>' : ''}
      ${m.invited ? '<span class="tag spk">发言中</span>' : ''}`;
    box.appendChild(row);
  });
}

function showAnnounce(a) {
  el('announceBar').style.display = '';
  el('announceText').textContent = a.text;
  clearTimeout(showAnnounce._t);
  showAnnounce._t = setTimeout(() => { el('announceBar').style.display = 'none'; }, 30000);
}

function addWall(item) {
  const box = el('wall');
  const tip = box.querySelector('.empty');
  if (tip) tip.remove();
  if (box.querySelector(`.wall-item[data-id="${item.id}"]`)) return;
  const node = document.createElement('div');
  node.className = 'wall-item' + (item.resolved ? ' done' : '');
  node.dataset.id = item.id;
  node.innerHTML = `
    <div class="head"><span class="tag spk">${U.esc(item.name)}</span><span>${U.fmtClock(item.t)}</span></div>
    <div class="body">${U.esc(item.text)}</div>`;
  box.appendChild(node);
}

function markWallDone(id) {
  const node = el('wall').querySelector(`.wall-item[data-id="${id}"]`);
  if (node) node.classList.add('done');
}

function applyDock() {
  const b = el('holdBtn');
  b.classList.toggle('invited', invited);
  if (!recording) b.textContent = invited ? '老师点你发言 · 按住说' : '按住说话 · 低声问';
}

// -------------------------------------------------------------- 课件页与随堂测
function renderSlide(s) {
  if (!s) return;
  const pill = el('slidePill');
  pill.style.display = '';
  pill.textContent = `第 ${s.index} 页 · ${s.title || '课件'}`;
  pill.title = (s.points || []).join('\n');
}

// -------------------------------------------------------------- 随堂任务与点名
function renderClasswork(item) {
  if (!item) return;
  el('classCard').style.display = '';
  el('classTitle').textContent = item.title || '随堂任务';
  el('classText').textContent = item.text || '';
  el('classDue').textContent = item.due ? `截止 ${item.due}` : '';
  const jb = el('classJump');
  if (jb) {
    jb.style.display = item.anchor ? '' : 'none';
    jb.onclick = item.anchor ? () => jumpToItem(item.anchor, item.text) : null;
  }
}

function renderRollcall() {
  const card = el('rollCard');
  if (!rollcall) { card.style.display = 'none'; return; }
  card.style.display = '';
  const checkedNames = (rollcall.checked || []).map((x) => x.name);
  const mine = rollcall.mine || {
    target: (rollcall.targets || []).includes(name),
    checked: checkedNames.includes(name),
    time: '',
  };
  const open = rollcall.state === 'open';
  el('rollTitle').textContent = open ? '老师点名了' : '点名已结束';
  el('rollText').textContent = `已到 ${rollcall.checked_count} / ${rollcall.target_count} 人` +
    (open ? '。被点到的同学点一下「我到了」。' : '。');
  el('rollMeta').textContent = mine.checked ? `已签到 ${mine.time}` :
    (mine.target ? (open ? '还没签到' : '未签到') : '这次没点到你');
  const btn = el('rollCheck');
  btn.style.display = mine.target ? '' : 'none';
  btn.disabled = !open || mine.checked || mine.status === 'leave';
  btn.textContent = mine.checked ? '已签到' : (open ? '我到了' : '已结束');
  const lv = el('rollLeave');
  if (lv) {
    lv.style.display = (mine.target && open && !mine.checked && mine.status !== 'leave') ? '' : 'none';
    lv.disabled = !open || mine.checked;
  }
  if (mine.status === 'leave') el('rollMeta').textContent = '已请假';
  else if (mine.status === 'late') el('rollMeta').textContent = '已记为迟到';
  const jb = el('rollJump');
  if (jb) {
    jb.style.display = rollcall.anchor ? '' : 'none';
    jb.onclick = rollcall.anchor ? () => jumpToItem(rollcall.anchor, rollcall.anchor_text) : null;
  }
}

el('rollCheck') && (el('rollCheck').onclick = () => {
  if (!rollcall || !ws || ws.readyState !== 1) return;
  ws.send(JSON.stringify({ type: 'checkin', id: rollcall.id }));
});
el('rollLeave') && (el('rollLeave').onclick = () => {
  if (!rollcall || !ws || ws.readyState !== 1) return;
  const note = prompt('请假原因（可留空）') || '';
  ws.send(JSON.stringify({ type: 'leave', note }));
  showBubble('已提交请假，等老师确认。');
});

function renderQuiz(q, action) {
  if (!q || !q.options || !q.options.length) {
    el('quizCard').style.display = 'none';
    return;
  }
  quiz = q;
  el('quizCard').style.display = '';
  el('quizTitle').textContent = q.question;
  el('quizOpts').innerHTML = q.options.map((o, i) => {
    const cls = 'opt' + (myVote === i ? ' on' : '') + (q.correct === i ? ' right' : '');
    const cnt = q.state === 'open' && q.total ? ` <span class="cnt">${q.counts[i]}</span>` : '';
    return `<button class="${cls}" data-i="${i}">${String.fromCharCode(65 + i)}. ${U.esc(o)}${q.correct === i ? ' ✓' : ''}${cnt}</button>`;
  }).join('');
  el('quizOpts').querySelectorAll('.opt').forEach((b) => {
    b.onclick = () => {
      if (quiz.state !== 'open') return;
      myVote = Number(b.dataset.i);
      if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'vote', index: myVote }));
      renderQuiz(quiz);
    };
  });
  el('quizMeta').textContent = `${q.total} 人作答` + (q.state === 'closed' ? ' · 已结束' : '');
  el('quizMine').textContent = myVote == null ? '' : `我选了 ${String.fromCharCode(65 + myVote)}`;
  if (action === 'close' || q.state === 'closed') {
    showBubble(q.correct == null ? '这道题结束了。' : `正确答案是 ${String.fromCharCode(65 + q.correct)}。`);
  }
}

function showBubble(text, anchor) {
  const b = el('bubble');
  b.innerHTML = U.esc(text) + (anchor ? ` <span class="anchor" data-anchor="${anchor}">定位</span>` : '');
  b.classList.add('show');
  b.querySelectorAll('.anchor').forEach((a) => {
    a.onclick = () => {
      const node = document.querySelector(`.item[data-id="${a.dataset.anchor}"]`);
      if (node) {
        node.scrollIntoView({ behavior: 'smooth', block: 'center' });
        node.style.outline = '2px solid #2563eb';
        setTimeout(() => { node.style.outline = ''; }, 1200);
      }
    };
  });
  clearTimeout(showBubble._t);
  showBubble._t = setTimeout(() => b.classList.remove('show'), 8000);
}

// -------------------------------------------------------------- 低声指令
async function startRecording() {
  if (!ws || ws.readyState !== 1 || recording) return;
  recording = true;
  el('holdBtn').classList.add('recording');
  el('holdBtn').textContent = invited ? '正在听 · 全班可见' : '正在听…松开发送';
  ws.send(JSON.stringify({ type: 'listen_start', speak: invited }));
  try {
    mic = await window.createMic((buf) => { if (ws && ws.readyState === 1) ws.send(buf); });
  } catch (e) {
    recording = false;
    el('holdBtn').classList.remove('recording');
    applyDock();
    showBubble('麦克风不可用，可以点下面的快捷按钮。');
  }
}

function stopRecording() {
  if (!recording) return;
  recording = false;
  el('holdBtn').classList.remove('recording');
  applyDock();
  if (mic) { mic.close(); mic = null; }
  if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'listen_end' }));
}

const btn = el('holdBtn');
btn.addEventListener('pointerdown', (e) => { e.preventDefault(); startRecording(); });
btn.addEventListener('pointerup', (e) => { e.preventDefault(); stopRecording(); });
btn.addEventListener('pointerleave', () => stopRecording());
btn.addEventListener('pointercancel', () => stopRecording());

el('textBtn').onclick = () => {
  const t = prompt('输入一句指令（例如：重复一下 / 这是什么意思 / 标记）');
  if (t && ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'command', text: t }));
};

document.querySelectorAll('.dock-quick button[data-cmd]').forEach((b) => {
  b.onclick = () => {
    if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'command', text: b.dataset.cmd }));
  };
});

document.querySelectorAll('.dock-quick button[data-act="ask"]').forEach((b) => {
  b.onclick = () => {
    if (!ws || ws.readyState !== 1) return;
    const t = prompt('公开提问（全班和老师都能看到）');
    if (t && t.trim()) ws.send(JSON.stringify({ type: 'public_question', text: t.trim() }));
  };
});

el('handBtn').onclick = () => {
  if (!ws || ws.readyState !== 1) return;
  handUp = !handUp;
  ws.send(JSON.stringify({ type: handUp ? 'raise_hand' : 'lower_hand' }));
  el('handBtn').classList.toggle('on', handUp);
  el('handBtn').textContent = handUp ? '已举手 · 取消' : '举手';
};

el('btnMode').onclick = () => {
  compact = !compact;
  el('btnMode').textContent = compact ? '看全部' : '只看重点';
  el('modePill').textContent = compact ? '精简模式' : '要点模式';
  rerender();
};

// 回看 60 秒：低头抄笔记漏掉的句子，抬手就能补
el('btnTail').onclick = openTail;
el('tailClose').onclick = () => el('tailMask').classList.remove('show');
el('termClose').onclick = () => el('termMask').classList.remove('show');
el('termJump').onclick = () => {
  const g = curTerm;
  el('termMask').classList.remove('show');
  if (g && g.item_id) jumpTo(g.item_id);
};

// 三态反馈：不开口也能让老师知道"这段我跟丢了"
document.querySelectorAll('#fbBar .fb').forEach((b) => {
  b.onclick = () => {
    if (!ws || ws.readyState !== 1) return;
    ws.send(JSON.stringify({ type: 'feedback', kind: b.dataset.k, id: lastItemId }));
  };
});

el('btnNote').onclick = async () => {
  const res = await fetch(`/api/sessions/${code}/note`);
  const text = await res.text();
  const blob = new Blob([text], { type: 'text/markdown;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `课堂笔记-${code}.md`;
  a.click();
  URL.revokeObjectURL(a.href);
};

if (code && name) {
  // 先确认这个码还行：服务重启过、老师已结束课堂时直接说明原因，别让人对着"重连中"干等
  fetch(`/api/sessions/${code}`)
    .then((r) => {
      if (r.status === 404) { location.replace('/student?err=nocode'); return null; }
      return r.ok ? r.json() : null;
    })
    .then((d) => {
      if (!d) return;
      connect();
      // 直接分享"全文"给同学：/student?code=xxxx&full=1
      if (new URLSearchParams(location.search).get('full') === '1') openFull();
    })
    .catch(() => connect());          // 网络抖动时照常尝试，onclose 里的 4404 还能兜底
}

// -------------------------------------------------------------- 字号档位
// 后排、投影、视力不好，都靠这一颗按钮解决；档位记在这台设备上，下次进来还是它。
const READ_LEVELS = [
  { label: '标准', cls: '' },
  { label: '大字', cls: 'read-large' },
  { label: '特大', cls: 'read-xl' },
];
let readIndex = 0;

function applyRead(level) {
  READ_LEVELS.forEach((l) => { if (l.cls) document.body.classList.remove(l.cls); });
  readIndex = (level + READ_LEVELS.length) % READ_LEVELS.length;
  const cur = READ_LEVELS[readIndex];
  if (cur.cls) document.body.classList.add(cur.cls);
  const btn = el('btnRead');
  if (btn) btn.textContent = `字号 ${cur.label}`;
  try { localStorage.setItem('classroomReadLevel', String(readIndex)); } catch (e) { /* 隐身模式就算了 */ }
}

try {
  applyRead(Number(localStorage.getItem('classroomReadLevel') || 0));
} catch (e) {
  applyRead(0);
}
el('btnRead').onclick = () => applyRead(readIndex + 1);

// ---------------------------------------------------------------- 显示模式
// 教室光线差别很大：后排想宽行距、投影想高对比、手机夜里想深色。
const VIEW_LEVELS = [
  { label: '标准', cls: '' },
  { label: '宽行距', cls: 'st-loose' },
  { label: '深色', cls: 'st-dark' },
  { label: '高对比', cls: 'st-contrast' },
];
let viewIndex = 0;

function applyView(level) {
  VIEW_LEVELS.forEach((l) => { if (l.cls) document.body.classList.remove(l.cls); });
  viewIndex = (level + VIEW_LEVELS.length) % VIEW_LEVELS.length;
  const cur = VIEW_LEVELS[viewIndex];
  if (cur.cls) document.body.classList.add(cur.cls);
  const btn = el('btnView');
  if (btn) btn.textContent = `显示 ${cur.label}`;
  try { localStorage.setItem('classroomViewLevel', String(viewIndex)); } catch (e) {}
}

try {
  applyView(Number(localStorage.getItem('classroomViewLevel') || 0));
} catch (e) {
  applyView(0);
}
if (el('btnView')) el('btnView').onclick = () => applyView(viewIndex + 1);
