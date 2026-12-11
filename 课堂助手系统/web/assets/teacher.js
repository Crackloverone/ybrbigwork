const code = U.qs('code');
const token = U.qs('token');
let ws = null;
let mic = null;
let live = false;
let lastCaption = '';
let lastStable = 0;
let stats = {};
let tasks = [];
let rollcall = null;
let hotwordList = [];
let initialized = false;
let recording = true;
let lang = 'off';
let closing = null;
let calendar = null;
let calWeek = '';
const itemCache = new Map();
const LANG_LABEL = { off: '关', en: '英', ja: '日' };

const el = (id) => document.getElementById(id);
const caption = el('caption');
let liveLines = [];
if (U.qs('code')) {
  const link = el('liveContent');
  if (link) link.href = `/content?code=${encodeURIComponent(U.qs('code'))}${token ? `&token=${encodeURIComponent(token)}` : ''}`;
}

function renderLive(partial) {
  const box = el('live3');
  if (!box) return;
  if (!liveLines.length && !partial) {
    box.innerHTML = '<div class="live3-row muted">点「开始上课」后，这里只留最近三行。</div><div class="live3-row muted"></div><div class="live3-row muted"></div>';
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

function pushLive(text) {
  text = (text || '').trim();
  if (!text) return;
  if (liveLines[liveLines.length - 1] === text) return;
  liveLines.push(text.slice(0, 160));
  if (liveLines.length > 3) liveLines = liveLines.slice(-3);
  renderLive('');
}

// 稳定前缀提交：钉住的字正常显示，还没稳定的尾巴浅色，学生不会看到字来回跳
function renderLiveParts(committed, tail, full) {
  const box = el('live3');
  if (!box) return;
  if (!full) { renderLive(''); return; }
  const lines = liveLines.slice(-2);
  while (lines.length < 2) lines.unshift('');
  const head = committed || '';
  const rest = tail === undefined ? full.slice(head.length) : tail;
  const html = U.esc(head) + (rest ? `<span class="tail">${U.esc(rest)}</span>` : '');
  box.innerHTML = lines.map((t) => `<div class="live3-row${t ? '' : ' muted'}">${t ? U.esc(t) : '&nbsp;'}</div>`).join('')
    + `<div class="live3-row now">${html || '&nbsp;'}</div>`;
}

if (!code) {
  el('createMask').classList.add('show');
}

el('createCancel').onclick = () => location.replace('/student');
el('createGo').onclick = async () => {
  const title = el('createTitle').value.trim();
  const material = el('createMaterial').value.trim();
  const errBox = el('createErr');
  errBox.style.display = 'none';
  if (!title) { el('createTitle').focus(); return; }
  const btn = el('createGo');
  btn.disabled = true;
  btn.textContent = '创建中…';
  try {
    const res = await fetch('/api/sessions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title, material }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (!data.code) throw new Error('返回里没有课程码');
    location.replace(`/teacher?code=${data.code}&token=${data.teacher_token}`);
  } catch (e) {
    // 后端没起来时 fetch 会直接抛错，过去这里什么都不显示，看着就是"点了没反应"
    errBox.textContent = `创建失败：${e.message}。请确认启动窗口还开着、没有被关掉，然后刷新本页重试。`;
    errBox.style.display = '';
    btn.disabled = false;
    btn.textContent = '创建并进入';
  }
};

// -------------------------------------------------------------- 连接
let reconnectTimer = null;
let pingTimer = null;
function connect() {
  clearTimeout(reconnectTimer);
  ws = new WebSocket(`${U.wsBase()}/ws/teacher/${code}?token=${encodeURIComponent(token)}`);
  ws.onopen = () => {
    el('codePill').style.display = '';
    el('codePill').textContent = `课程码 ${code}`;
    clearInterval(pingTimer);
    pingTimer = setInterval(() => {
      if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'ping' }));
    }, 20000);
  };
  ws.onclose = () => {
    el('enginePill').textContent = '连接断开，正在重连…';
    if (!initialized) {
      el('createMask').classList.add('show');
      el('stageHint').textContent = '课程码或令牌无效，请重新创建课堂';
      return;
    }
    if (!stats || stats.status !== 'ended') {
      reconnectTimer = setTimeout(connect, 1500);
    }
  };
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    handle(msg);
  };
}

function handle(msg) {
  switch (msg.type) {
    case 'init': {
      initialized = true;
      el('className').textContent = msg.snapshot.title;
      el('enginePill').textContent = msg.engine ? '本地识别 · 就绪' : '识别未就绪 · 可演练';
      el('enginePill').className = 'pill ' + (msg.engine ? 'on' : '');
      if (msg.engine_error) el('enginePill').title = msg.engine_error;
      stats = msg.snapshot;
      renderStats();
      (msg.items || []).forEach(addItem);
      const lastItem = (msg.items || []).slice(-1)[0];
      if (lastItem) setStageText(lastItem);
      if (msg.roster) renderRoster(msg.roster);
      (msg.wall || []).forEach(addWall);
      (msg.announces || []).forEach(addAnnounce);
      if (msg.quiz) renderQuiz(msg.quiz);
      if (msg.slide) renderSlide(msg.slide);
      if (msg.courseware) renderCourseware(msg.courseware);
      if (msg.slide_stats) renderSlideStats(msg.slide_stats);
      (msg.homework || []).forEach(addHomework);
      tasks = msg.tasks || [];
      rollcall = msg.rollcall || null;
      lang = msg.lang || (msg.snapshot && msg.snapshot.lang) || 'off';
      updateLangBtn();
      applyTranslations();
      closing = msg.closing || (msg.snapshot && msg.snapshot.closing) || null;
      renderTasks();
      renderRollcall();
      if (closing && msg.snapshot && msg.snapshot.status === 'ended') showClosing(closing);
      if (msg.digest) renderDigest(msg.digest);
      if (msg.feedback) renderFeedback(msg.feedback);
      if (msg.recording === false) setRecording(false);
      if (msg.speaker) {
        el('voicePill').style.display = '';
        el('voicePill').className = 'pill on';
      }
      setHotwords(msg.hotwords || []);
      live = msg.snapshot.status === 'live';
      updateLive();
      if (msg.snapshot.session_type === 'exam') {
        el('stageHint').textContent = '考试模式 · 已开启课堂记录，发布考试后在任务页计时收卷';
      }
      if (live && caption.querySelector('.placeholder')) {
        caption.innerHTML = '<span class="placeholder">正在听。开口说话，字幕会在这里逐字出现。</span>';
      }
      el('clockPill').textContent = U.fmtClock(msg.snapshot.clock || 0);
      el('btnHot').style.display = '';
      break;
    }
    case 'partial':
      lastStable = msg.stable_len || 0;
      renderCaption(msg.text, lastStable);
      renderLiveParts(msg.committed, msg.tail, msg.text);
      if (msg.streaming) {
        el('enginePill').title = '真流式识别：逐帧出字';
      }
      break;
    case 'review_tip':
      reviewTips.set(msg.id, msg);
      updateFixBadge();
      break;
    case 'voice_cmd':
      renderVoiceCmd(msg);
      break;
    case 'voice_done':
      renderVoiceDone(msg);
      break;
    case 'cmd_listening':
      el('cmdState').textContent = msg.on ? '正在听…' : '按住说话';
      el('cmdHold').classList.toggle('on', !!msg.on);
      if (msg.hints && msg.on) el('cmdHint').textContent = msg.hints;
      break;
    case 'replay': {
      if (msg.item) {
        setStageText(msg.item);
        el('stageHint').textContent = `回看 ${msg.item.time || ''} 那一句`;
        playClip((msg.item.audio || {}).url);
      }
      break;
    }
    case 'talk_gate': {
      // 学生按住说话：老师通道暂缓收句，避免把学生手机外放录成讲课内容
      const tip = el('gateTip');
      if (tip) {
        tip.hidden = !msg.on;
        tip.textContent = msg.on ? `${msg.by || '学生'} 正在发言 · 老师通道暂缓` : '';
      }
      break;
    }
    case 'capture': {
      const c = msg.capture || {};
      const badge = el('capBadge');
      if (badge) {
        const state = c.state || 'ok';
        badge.hidden = false;
        badge.className = 'cap-badge ' + (state === 'ok' ? '' : state);
        badge.textContent = `${c.captureRate || '?'}Hz · 丢帧 ${(((c.drop_rate || 0) * 100) || 0).toFixed(1)}%`;
        badge.title = `设备 ${c.device || '默认'}｜回声消除 ${c.echoCancellation ? '开' : '关'}`;
        if (state === 'bad') badge.textContent += ' · 采集异常';
      }
      break;
    }
    case 'enroll':
      el('micMask').classList.add('show');
      el('micResult').innerHTML = `<div class="hint mic-warn">${U.esc(msg.hint || '请朗读 10 秒')}</div>`;
      break;
    case 'enroll_done':
      el('micResult').innerHTML = msg.ok
        ? `<div class="mic-verdict green">声纹已注册（${msg.seconds || 0}s）</div><div class="hint">${U.esc(msg.advice || '')}</div>`
        : `<div class="mic-bad">${U.esc(msg.message || '注册失败')}</div>`;
      break;
    case 'ui':
      if (msg.action === 'font_up') {
        document.body.classList.add('font-up');
        el('stageHint').textContent = '老师把字幕放大了一档';
      }
      break;
    case 'item':
      addItem(msg.item);
      renderLive('');
      stats.items = (stats.items || 0) + 1;
      stats.keypoints = (stats.keypoints || 0) + (msg.item.importance >= 2 ? 1 : 0);
      renderStats();
      break;
    case 'clock':
      el('clockPill').textContent = U.fmtClock(msg.clock);
      break;
    case 'status':
      live = !!msg.live;
      updateLive();
      if (!msg.live) {
        el('btnStop').disabled = true;
        el('btnPause').disabled = true;
        el('btnStart').disabled = false;
        el('btnNote').style.display = '';
        if (msg.paused) el('stageHint').textContent = '已暂停';
        if (msg.ended && closing) showClosing(closing);
      }
      break;
    case 'closing':
      closing = msg.closing || null;
      if (closing) showClosing(closing);
      break;
    case 'lang':
      lang = msg.lang || 'off';
      updateLangBtn();
      applyTranslations();
      if (lang !== 'off') el('stageHint').textContent = `多语言字幕：${LANG_LABEL[lang]}，译文会在原文下方陆续出现`;
      break;
    case 'item_translation': {
      const item = itemCache.get(msg.id);
      if (!item) break;
      item.translations = item.translations || {};
      item.translations[msg.lang] = msg.text;
      applyTranslationToNodes(item);
      break;
    }
    case 'presence':
      stats.students = msg.students.length;
      renderStats();
      break;
    case 'roster':
      renderRoster(msg);
      stats.online = msg.online;
      renderStats();
      break;
    case 'wall':
      if (msg.action === 'add') addWall(msg.item);
      if (msg.action === 'resolve') markWallDone(msg.id);
      break;
    case 'announce':
      addAnnounce(msg.item);
      break;
    case 'announce_ok':
      el('announceInput').value = '';
      el('stageHint').textContent = '公告已发到全班';
      break;
    case 'quiz':
      renderQuiz(msg.quiz);
      break;
    case 'slide':
      renderSlide(msg.slide);
      break;
    case 'homework':
      addHomework(msg.item);
      if (currentTab() === 'calendar') loadCalendar(calWeek);
      break;
    case 'classwork':
      el('stageHint').textContent = '随堂任务已发到学生端';
      if (currentTab() === 'calendar') loadCalendar(calWeek);
      break;
    case 'task_candidate':
      upsertTask(msg.task);
      renderTasks();
      el('stageHint').textContent = `识别到一条${kindText(msg.task.kind)}，等你确认`;
      if (currentTab() === 'calendar') loadCalendar(calWeek);
      break;
    case 'task_update':
      upsertTask(msg.task);
      renderTasks();
      if (currentTab() === 'calendar') loadCalendar(calWeek);
      break;
    case 'rollcall':
      rollcall = msg.rollcall;
      renderRollcall();
      break;
    case 'quiz_toast':
      break;
    case 'student_activity': {
      const box = el('activity');
      if (box.classList.contains('empty')) { box.classList.remove('empty'); box.innerHTML = ''; }
      const line = document.createElement('div');
      line.className = 'mini-row';
      line.innerHTML = `<span>${U.esc(msg.student)}</span><b>${labelIntent(msg.intent)}</b>`;
      box.prepend(line);
      while (box.children.length > 6) box.lastChild.remove();
      break;
    }
    case 'note_ready':
      el('btnNote').style.display = '';
      el('stageHint').textContent = '课堂已结束，笔记已生成';
      break;
    case 'hotwords':
      setHotwords(msg.hotwords || []);
      break;
    case 'digest':
      renderDigest(msg);
      break;
    case 'feedback':
      renderFeedback(msg.stats || []);
      if (msg.alert) showFbAlert(msg.alert);
      break;
    case 'feedback_alert':
      showFbAlert(msg);
      break;
    case 'item_update':
      updateItem(msg.item, msg.reason);
      if (msg.item && msg.item.corrected) {
        reviewTips.delete(msg.item.id);
        updateFixBadge();
      }
      break;
    case 'record':
      setRecording(msg.on);
      el('stageHint').textContent = msg.on ? '继续记录' : '这段只显示，不留档';
      break;
    case 'tuned':
      el('btnFast').textContent = msg.fast ? '低延迟 开' : '低延迟 关';
      el('latPill').textContent = `切句 ${msg.hangover}ms`;
      break;
    case 'correct_ok':
      el('stageHint').textContent = msg.learned ? `已更正，并学会热词「${msg.learned}」` : '已更正这一句';
      if (msg.hotwords) setHotwords(msg.hotwords);
      if (msg.id) { reviewTips.delete(msg.id); updateFixBadge(); }
      break;
    case 'error':
      el('stageHint').textContent = msg.message || '操作被拒绝';
      break;
    case 'pong':
      break;
  }
}

function labelIntent(i) {
  return {
    repeat: '请求重复', slower: '切换精简', explain: '追问含义', mark: '标记疑问',
    command: '指令', join: '进入课堂', leave: '离开课堂', raise_hand: '举手',
    lower_hand: '放下手', ask: '公开提问', invited: '已点名发言', speak: '发言',
  }[i] || '互动';
}

// -------------------------------------------------------------- 班级房间
function renderRoster(r) {
  el('rosterHint').textContent = `${r.online} 人在线` + (r.hands.length ? ` · ${r.hands.length} 人举手` : '');
  renderAtt(r);
  const box = el('roster');
  if (!r.members.length) {
    box.innerHTML = '<div class="empty">把课程码发给学生，他们进来后会出现在这里。</div>';
    return;
  }
  box.innerHTML = '';
  r.members.forEach((m) => {
    const row = document.createElement('div');
    row.className = 'member' + (m.online ? '' : ' off') + (m.hand ? ' hand' : '');
    row.innerHTML = `
      <i class="dot"></i>
      <span class="nm">${U.esc(m.name)}</span>
      ${m.hand ? '<span class="tag hand">举手</span>' : ''}
      ${m.invited ? '<span class="tag spk">发言中</span>' : ''}
      <button class="ghost tiny" data-name="${U.esc(m.name)}">${m.invited ? '结束' : '点名'}</button>`;
    row.querySelector('button').onclick = () => {
      ws.send(JSON.stringify({ type: m.invited ? 'uninvite' : 'invite', name: m.name }));
    };
    box.appendChild(row);
  });
}

function addAnnounce(a) {
  if (!a || !a.id) return;
  const box = el('teacherLog');
  if (box.querySelector(`.announce-row[data-id="${a.id}"]`)) return;
  const tip = box.querySelector('.empty');
  if (tip) tip.remove();
  const node = document.createElement('div');
  node.className = 'kp announce-row';
  node.dataset.id = a.id;
  node.innerHTML = `<div>公告：${U.esc(a.text)}</div><div class="meta"><span>${U.fmtClock(a.t)}</span><span>全班可见</span></div>`;
  box.prepend(node);
}

function addWall(item) {
  if (!item || !item.id) return;
  const box = el('wall');
  if (box.querySelector(`.wall-item[data-id="${item.id}"]`)) return;
  const tip = box.querySelector('.empty');
  if (tip) tip.remove();
  const node = document.createElement('div');
  node.className = 'wall-item';
  node.dataset.id = item.id;
  node.innerHTML = `
    <div class="head"><span class="tag spk">${U.esc(item.name)}</span><span>${U.fmtClock(item.t)}</span></div>
    <div class="body">${U.esc(item.text)}</div>
    <button class="ghost tiny">标为已解答</button>`;
  node.querySelector('button').onclick = () => {
    ws.send(JSON.stringify({ type: 'resolve_question', id: item.id }));
  };
  box.appendChild(node);
  el('wallHint').textContent = `${box.querySelectorAll('.wall-item').length} 条`;
}

function markWallDone(id) {
  const node = el('wall').querySelector(`.wall-item[data-id="${id}"]`);
  if (node) {
    node.classList.add('done');
    node.querySelector('button').textContent = '已解答';
  }
}

// -------------------------------------------------------------- 上课控制台
document.querySelectorAll('.console .tab').forEach((t) => {
  t.onclick = () => {
    document.querySelectorAll('.console .tab').forEach((x) => x.classList.toggle('on', x === t));
    document.querySelectorAll('.console .tab-pane').forEach((p) => p.classList.toggle('on', p.dataset.pane === t.dataset.tab));
    onTab(t.dataset.tab);
  };
});

function currentTab() {
  const t = document.querySelector('.console .tab.on');
  return t ? t.dataset.tab : '';
}

function onTab(name) {
  if (name === 'calendar') loadCalendar(calWeek);
}

function renderQuiz(q) {
  if (!q || !q.options) return;
  const total = q.total || 0;
  const max = Math.max(1, ...q.counts);
  el('quizStat').innerHTML = `
    <div class="q-line">${U.esc(q.question)} <span class="hint">${q.state === 'closed' ? '已结束' : '进行中'} · ${total} 人作答</span></div>
    ${q.options.map((o, i) => `
      <div class="bar-row">
        <span class="bar-label">${String.fromCharCode(65 + i)}. ${U.esc(o)}${q.correct === i ? ' ✓' : ''}</span>
        <span class="bar"><i style="width:${Math.round((q.counts[i] / max) * 100)}%"></i></span>
        <span class="bar-num">${q.counts[i]}</span>
      </div>`).join('')}`;
  el('quizStat').classList.remove('empty');
}

function renderSlide(s) {
  if (!s) return;
  slideIndex = s.index;
  slidePoints = s.points || [];
  el('slideNow').innerHTML = `
    <div class="slide-card">
      <div class="slide-head">第 ${s.index} 页 · ${U.esc(s.title || '未命名')}</div>
      <ul>${(s.points || []).map((p) => `<li>${U.esc(p)}</li>`).join('')}</ul>
      <div class="hint">${U.fmtClock(s.t)} 同步 · 学生端顶部显示同一页</div>
    </div>`;
  renderSlideStats(slideStats);
  markCwActive(s.index);
}

// -------------------------------------------------------------- 课件导入
let coursewarePages = [];

function markCwActive(index) {
  const box = el('cwList');
  if (!box) return;
  box.querySelectorAll('.cw-chip').forEach((chip) => {
    chip.classList.toggle('on', Number(chip.dataset.index) === Number(index));
  });
}

function renderCourseware(pages) {
  coursewarePages = pages || [];
  const box = el('cwList');
  if (!box) return;
  if (!coursewarePages.length) {
    box.innerHTML = '<div class="empty">还没导入课件。导入后点某一页，就能直接同步到全班屏幕。</div>';
    return;
  }
  box.innerHTML = '';
  coursewarePages.forEach((p) => {
    const chip = document.createElement('button');
    chip.className = 'cw-chip';
    chip.dataset.index = p.index;
    chip.title = (p.points || []).join('\n');
    chip.innerHTML = `<span class="cw-no">${p.index}</span><span class="cw-title">${U.esc(p.title)}</span>`;
    chip.onclick = () => {
      el('slideTitle').value = p.title || '';
      el('slidePoints').value = (p.points || []).join('\n');
      el('slideIdx').value = p.index;
      sendSlide();
    };
    box.appendChild(chip);
  });
  markCwActive((stats.slide && stats.slide.index) || 0);
}

function sendSlide() {
  const title = el('slideTitle').value.trim();
  const points = el('slidePoints').value;
  const index = Number(el('slideIdx').value) || 1;
  if (!title && !points.trim()) { el('slideTitle').focus(); return; }
  if (!ws || ws.readyState !== 1) return;
  ws.send(JSON.stringify({ type: 'set_slide', title, points, index }));
}

el('cwGo').onclick = async () => {
  const file = el('cwFile').files[0];
  const hint = el('cwHint');
  if (!file) { hint.textContent = '先选一个 .pptx / .docx / .txt 文件'; return; }
  hint.textContent = `解析中…（${(file.size / 1024).toFixed(0)} KB）`;
  try {
    const res = await fetch(
      `/api/sessions/${code}/courseware?name=${encodeURIComponent(file.name)}&token=${encodeURIComponent(token)}`,
      { method: 'POST', body: file });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    renderCourseware(data.pages || []);
    setHotwords(data.hotwords || []);
    if (!el('slideTitle').value && data.pages && data.pages.length) {
      el('slideTitle').value = data.pages[0].title || '';
      el('slidePoints').value = (data.pages[0].points || []).join('\n');
      el('slideIdx').value = data.pages[0].index;
    }
    hint.textContent = `已解析 ${data.page_count} 页 · 热词 ${data.hotwords.length} 个（新增 ${data.hotwords_added}）· 点某一页即可同步`;
  } catch (e) {
    hint.textContent = `导入失败：${e.message}`;
  }
};

function addHomework(h) {
  const box = el('hwList');
  const tip = box.querySelector('.empty');
  if (tip) tip.remove();
  if (box.querySelector(`[data-id="${h.id}"]`)) return;
  const row = document.createElement('div');
  row.className = 'mini-row';
  row.dataset.id = h.id;
  row.innerHTML = `<span>${U.esc(h.text)}</span><b>${h.due ? '截止 ' + U.esc(h.due) : '已发布'}</b>`;
  box.prepend(row);
}

function renderAtt(r) {
  const box = el('attList');
  if (!r.members.length) { box.innerHTML = '<div class="empty">还没有学生进入课堂。</div>'; return; }
  box.innerHTML = r.members.map((m) => {
    const state = m.checked ? `已到 ${m.check_time}` : (rollcall ? '未到' : `${m.join} 进入`);
    return `
    <div class="mini-row att${m.online ? '' : ' off'}">
      <span>${U.esc(m.name)}　<i class="dot ${m.online ? 'on' : ''}"></i></span>
      <b class="${m.checked ? 'ok-text' : ''}">${state}${m.online ? '' : '（已离开）'}</b>
    </div>`;
  }).join('');
}

// -------------------------------------------------------------- 语音待办 / 点名
function kindText(kind) {
  return { homework: '作业', quiz: '随堂测', rollcall: '点名' }[kind] || '课堂任务';
}

function upsertTask(t) {
  if (!t || !t.id) return;
  const idx = tasks.findIndex((x) => x.id === t.id);
  if (idx >= 0) tasks[idx] = t; else tasks.push(t);
}

function taskCard(t) {
  const pending = t.status === 'pending';
  const polish = t.polish_state === 'doing' || !t.polish
    ? '润色中…'
    : (t.polish === 'local' ? '本地整理'
      : t.polish.startsWith('ollama:') ? `Ollama · ${t.polish.slice(7)}`
      : t.polish.startsWith('api:') ? `API · ${t.polish.slice(4)}` : t.polish);
  const status = pending ? polish
    : (t.status === 'published' ? '已发布' : '已忽略');
  const body = pending
    ? `<textarea data-role="text" rows="3">${U.esc(t.text || t.raw)}</textarea>
       <div class="task-row">
         <input data-role="due" value="${U.esc(t.due || '')}" placeholder="截止（可空），例如 下周一" />
         <button class="primary tiny" data-act="publish">发布</button>
         <button class="ghost tiny" data-act="repolish">重润</button>
         <button class="ghost tiny" data-act="ignore">忽略</button>
         ${t.anchor ? '<button class="ghost tiny" data-act="jump">回放</button>' : ''}
       </div>`
    : `<div class="task-final">${U.esc(t.text || t.raw)}${t.due ? ` · 截止 ${U.esc(t.due)}` : ''}</div>
       ${t.anchor ? '<div class="task-row"><button class="ghost tiny" data-act="jump">回放这句</button></div>' : ''}`;
  return `
    <div class="task-card${pending ? '' : ' done'}" data-id="${U.esc(t.id)}" data-anchor="${U.esc(t.anchor || '')}">
      <div class="task-top">
        <span class="tag kind-${U.esc(t.kind)}">${kindText(t.kind)}</span>
        <b>${U.esc(t.title || kindText(t.kind))}</b>
        <span class="task-status">${status}</span>
      </div>
      ${body}
      ${t.rollcall_unmatched && t.rollcall_unmatched.length
        ? `<div class="task-raw" style="color:#b45309">未匹配到已加入班级：${U.esc(t.rollcall_unmatched.join('、'))}。请确认姓名，或等学生加入后再发布。</div>` : ''}
      ${t.rollcall_mode === 'named' && !(t.targets || []).length
        ? '<div class="task-raw" style="color:#b45309">这句话里没有匹配到已加入班级的同学，发布后不会点到任何人。</div>' : ''}
      <div class="task-raw">原话：${U.esc(t.raw || '')}</div>
    </div>`;
}

function renderTasks() {
  const box = el('taskList');
  if (!box) return;
  const pending = tasks.filter((t) => t.status === 'pending').length;
  const badge = el('taskBadge');
  if (badge) {
    badge.hidden = pending === 0;
    badge.textContent = String(pending);
  }
  if (!tasks.length) {
    box.innerHTML = '<div class="empty">还没有识别到待办。开始讲课后，说到布置作业、随堂小测或点名，会出现在这里。</div>';
    return;
  }
  box.innerHTML = tasks.slice(-12).reverse().map(taskCard).join('');
}

function renderRollcall() {
  const box = el('rollNow');
  if (!box) return;
  if (!rollcall) {
    box.className = 'empty';
    box.textContent = '还没点名。语音说到“点名 / 签到”会先在「语音待办」里等你确认。';
    return;
  }
  const names = rollcall.targets || [];
  const checked = new Set((rollcall.checked || []).map((x) => x.name));
  const statusMap = rollcall.status || {};
  const statusLabel = { present: '到课', late: '迟到', leave: '请假', absent: '缺勤' };
  box.className = 'roll-now';
  box.innerHTML = `
    <div class="roll-head"><b>${rollcall.state === 'open' ? '点名中' : '点名已结束'}</b>
      <span class="hint">已到 ${rollcall.checked_count} / ${rollcall.target_count}</span></div>
    <div class="roll-names">${names.length ? names.map((n) => {
      const st = statusMap[n] || (checked.has(n) ? 'present' : '');
      return `<button class="roll-chip${st === 'present' || st === 'late' ? ' on' : ''}" data-name="${U.esc(n)}">
        ${st === 'present' || st === 'late' ? '✓' : st === 'leave' ? '假' : st === 'absent' ? '缺' : '○'} ${U.esc(n)}${st ? ' · ' + statusLabel[st] : ''}
      </button>`;
    }).join('') : '<span class="hint">这次没有在线学生可点。</span>'}</div>
    <div class="hint">点名字按 到课 → 迟到 → 请假 → 缺勤 循环切换；学生端点「我到了」会同步到这里。</div>`;
  if (rollcall.state === 'closed') {
    box.querySelectorAll('.roll-chip').forEach((b) => { b.disabled = true; });
  }
}

el('taskList') && el('taskList').addEventListener('click', (e) => {
  const card = e.target.closest('.task-card');
  if (!card) return;
  const id = card.dataset.id;
  const act = e.target.dataset.act;
  if (!act) return;
  if (act === 'ignore') {
    ws && ws.send(JSON.stringify({ type: 'ignore_task', id }));
    return;
  }
  if (act === 'repolish') {
    ws && ws.send(JSON.stringify({ type: 'repolish_task', id }));
    return;
  }
  if (act === 'jump') {
    jumpToItem(card.dataset.anchor);
    return;
  }
  if (act === 'publish') {
    const text = card.querySelector('[data-role="text"]').value.trim();
    const due = card.querySelector('[data-role="due"]').value.trim();
    if (!text) return;
    ws && ws.send(JSON.stringify({ type: 'publish_task', id, text, due }));
  }
});

el('taskCompose') && (el('taskCompose').onclick = () => {
  const text = el('taskManual').value.trim();
  if (!text || !ws) return;
  ws.send(JSON.stringify({ type: 'compose_task', text, kind: el('taskKind').value }));
  el('taskManual').value = '';
});

el('rollStart') && (el('rollStart').onclick = () => {
  ws && ws.send(JSON.stringify({ type: 'start_rollcall' }));
});
el('rollClose') && (el('rollClose').onclick = () => {
  ws && ws.send(JSON.stringify({ type: 'close_rollcall' }));
});
el('rollNow') && el('rollNow').addEventListener('click', (e) => {
  const b = e.target.closest('.roll-chip');
  if (!b || b.disabled) return;
  const current = (rollcall && (rollcall.status || {})[b.dataset.name]) || ((rollcall && (rollcall.checked || []).some((x) => x.name === b.dataset.name)) ? 'present' : '');
  const next = { '': 'present', present: 'late', late: 'leave', leave: 'absent', absent: 'present' }[current];
  ws && ws.send(JSON.stringify({ type: 'mark_attendance', name: b.dataset.name, status: next }));
});

// -------------------------------------------------------------- 摘要 / 反馈 / 记录
let slideStats = {};
let slideIndex = null;
let slidePoints = [];
let lastAlertId = '';

function renderDigest(d) {
  if (!d || !d.text) return;
  el('digestBar').style.display = '';
  el('digestText').textContent = d.text;
}

function renderSlideStats(stats) {
  slideStats = stats || {};
  // 当前页有要点时，把"一条都没讲到"的点也列出来——这是老师最该补讲的地方
  let keys;
  if (slideIndex != null && slidePoints.length) {
    keys = slidePoints.map((_, i) => `${slideIndex}-${i}`);
  } else {
    keys = Object.keys(slideStats).filter((k) => slideIndex == null || k.startsWith(`${slideIndex}-`));
  }
  if (!keys.length) { el('slideStats').innerHTML = ''; return; }
  const max = Math.max(1, ...keys.map((k) => slideStats[k] || 0));
  const missed = keys.filter((k) => !slideStats[k]).length;
  el('slideStats').innerHTML = `<div class="ss-head">这一页每条要点讲到的句数${missed ? ` · <b class="ss-miss">${missed} 点还没讲到</b>` : ''}</div>`
    + keys.map((k) => {
      const no = Number(k.split('-')[1]) + 1;
      const n = slideStats[k] || 0;
      const label = esc((slidePoints[no - 1] || '').slice(0, 14) || `第 ${no} 点`);
      return `<div class="ss-row${n ? '' : ' miss'}" title="${esc(slidePoints[no - 1] || '')}"><span>${label}</span><i><b style="width:${Math.round(n / max * 100)}%"></b></i><em>${n ? n + ' 句' : '还没讲到'}</em></div>`;
    }).join('');
}

function renderFeedback(stats) {
  stats = stats || [];
  const confused = stats.reduce((a, s) => a + s.confused, 0);
  el('fbHint').textContent = stats.length ? `${confused} 人次没懂 · ${stats.length} 条有反馈` : '没人反馈';
  if (!stats.length) {
    el('fbList').innerHTML = '<div class="empty">学生端有「懂了 / 没懂 / 再说」三个按钮，一点就回，不用出声。这里按句聚合并提示重讲。</div>';
    return;
  }
  el('fbList').innerHTML = stats.slice(0, 8).map((s) => `
    <div class="fb-row${s.confused ? ' hot' : ''}" data-id="${s.id}">
      <div class="fb-top"><span>${s.time}</span>
        <span class="fb-counts"><b class="ok">${s.understood}</b> 懂了 · <b class="no">${s.confused}</b> 没懂 · <b>${s.repeat}</b> 再说</span>
      </div>
      <div class="fb-text">${U.esc(s.text)}</div>
    </div>`).join('');
}

function showFbAlert(a) {
  if (!a) return;
  if (a.id && a.id === lastAlertId) return;
  lastAlertId = a.id || '';
  el('fbAlert').style.display = '';
  el('fbAlert').innerHTML = `<div><b>${a.kind === 'pace' ? '节奏提醒' : '重讲提醒'}</b>　${U.esc(a.text || '')}${a.confused ? `（${a.confused} 人没懂）` : ''}</div>
    <button class="ghost tiny" id="fbAlertX">知道了</button>`;
  el('fbAlertX').onclick = () => { el('fbAlert').style.display = 'none'; lastAlertId = ''; };
}

function setRecording(on) {
  const b = el('btnRecord');
  b.classList.toggle('on', on);
  b.textContent = on ? '● 记录中' : '○ 已停记';
  b.title = on ? '关掉后字幕照常上屏，但不写进笔记' : '当前这段只显示，不进笔记、不进术语表';
  recording = on;
}

// -------------------------------------------------------------- 渲染
function renderCaption(text, stable) {
  if (!text) return;
  lastCaption = text;
  const head = text.slice(0, stable);
  const tail = text.slice(stable);
  caption.innerHTML = `${U.esc(head)}<span class="tail">${U.esc(tail)}</span>`;
}

const seenItems = new Set();

// 低置信片段加波浪下划线：老师一眼看到"这四个字可能听错了"
function markSuspect(text, spans) {
  text = String(text || '');
  const rows = (spans || []).filter((s) => s && s.start >= 0 && s.end > s.start).slice(0, 6);
  if (!rows.length) return U.esc(text);
  let out = '';
  let pos = 0;
  rows.forEach((s) => {
    const a = Math.min(text.length, s.start);
    const b = Math.min(text.length, s.end);
    if (a < pos) return;
    out += U.esc(text.slice(pos, a));
    out += `<span class="sus" title="${s.reason === 'near_hotword' ? '和课件热词只差一个音' : '这段声音太小或含糊'}">${U.esc(text.slice(a, b))}</span>`;
    pos = b;
  });
  return out + U.esc(text.slice(pos));
}

// 一条字幕在老师端有两种显示：课堂流里给原话，关键点里给压过的一句
function itemInner(item, full) {
  const raw = item.redacted ? '（个人信息，已过滤）' : (full ? item.text : (item.bullet || item.text));
  const body = markSuspect(raw, item.redacted ? [] : item.suspect);
  const bind = item.bind
    ? `<span class="tag bind" title="${U.esc(item.bind.point || '')}">${item.bind.index}-${item.bind.no + 1}</span>` : '';
  const voiceLabel = (item.voice && item.voice.label) || '';
  const spk = item.speaker === '生' ? '<span class="tag spk">学生发言</span>'
    : (item.speaker === '他'
      ? `<span class="tag warn" title="声纹判定：${U.esc(voiceLabel || '不像老师本人')}">${U.esc(voiceLabel || '可能非老师')}</span>` : '');
  const fix = item.corrected ? '<span class="tag ok">已校正</span>' : '';
  const eph = item.ephemeral ? '<span class="tag">临时·不入档</span>' : '';
  const red = item.redacted ? '<span class="tag red">已过滤</span>' : '';
  const conf = (item.low_conf && !item.corrected)
    ? `<span class="conf-badge" title="没有 softmax 概率，用前缀稳定度+声学质量估的">待核对 ${Math.round((item.conf || 0) * 100)}%</span>` : '';
  const play = item.audio && item.audio.url
    ? `<button class="play-btn" data-audio="${U.esc(item.audio.url)}" title="听这一句的原声">▶ 原声</button>` : '';
  const tr = item.translations && item.translations[lang]
    ? `<div class="trans">${U.esc(item.translations[lang])}</div>` : '';
  return `<div>${body}</div>${tr}
    <div class="meta">
      <span>${item.time || ''}</span><span>${U.kindLabel(item.kinds || [])}</span>
      ${bind}${spk}${fix}${eph}${red}${conf}${play}
      <button class="ghost tiny fix" data-id="${item.id}">纠错</button>
      <button class="ghost tiny lab" data-id="${item.id}" data-label="重点">标重点</button>
      <button class="ghost tiny lab" data-id="${item.id}" data-label="作业">标作业</button>
      <button class="ghost tiny lab" data-id="${item.id}" data-label="闲话">标闲话</button>
    </div>`;
}

// 老师课上顺手点一下，就攒下一条真实标注：后面算"重点句"的准确率、回顾误差都要靠它
function bindLabel(root) {
  root.querySelectorAll('.lab').forEach((b) => {
    b.onclick = async (e) => {
      e.stopPropagation();
      const id = b.dataset.id;
      const label = b.dataset.label;
      try {
        const r = await fetch(`/api/sessions/${code}/items/${id}/label?token=${encodeURIComponent(token)}`,
          { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ label }) });
        if (!r.ok) throw new Error(await r.text());
        const row = b.closest('.item') || b.parentElement;
        row.querySelectorAll('.lab').forEach((x) => { x.classList.remove('on'); });
        b.classList.add('on');
      } catch (err) {
        alert(`标注没存上：${err.message}`.slice(0, 80));
      }
    };
  });
}

function bindFix(root) {
  root.querySelectorAll('.fix').forEach((b) => {
    b.onclick = (e) => {
      e.stopPropagation();
      const id = b.dataset.id;
      const node = el('teacherLog').querySelector(`[data-id="${id}"] > div`);
      const cur = node ? node.textContent : '';
      const next = prompt('改这一句（只改错字即可，改动的那一小段会学成热词）', cur);
      if (next === null) return;
      if (next.trim() && next.trim() !== cur) {
        ws.send(JSON.stringify({ type: 'correct_item', id, text: next.trim() }));
      }
    };
  });
}

function translationText(item) {
  if (!item || lang === 'off') return '';
  return (item.translations && item.translations[lang]) || '';
}

function applyTranslationToNodes(item) {
  document.querySelectorAll('.kp').forEach((node) => {
    if (node.dataset.id !== item.id) return;
    const text = translationText(item);
    let tr = node.querySelector('.trans');
    if (!text) { if (tr) tr.remove(); return; }
    if (!tr) {
      tr = document.createElement('div');
      tr.className = 'trans';
      const first = node.querySelector('div');
      if (first) first.after(tr); else node.prepend(tr);
    }
    tr.textContent = text;
  });
}

function applyTranslations() {
  itemCache.forEach((item) => applyTranslationToNodes(item));
}

function updateLangBtn() {
  const b = el('btnLang');
  if (!b) return;
  b.textContent = `译文 ${LANG_LABEL[lang] || '关'}`;
  b.classList.toggle('on', lang !== 'off');
}

// -------------------------------------------------------------- 课堂流：单条目 / 全文
let streamTab = 'single';
let fullRows = [];

function addFullItem(item) {
  if (!item || !item.id) return;
  const text = item.display || item.text || '';
  if (!text) return;
  const row = { id: item.id, text, speaker: item.speaker || '师' };
  const idx = fullRows.findIndex((r) => r.id === row.id);
  if (idx >= 0) fullRows[idx] = row; else fullRows.push(row);
  if (streamTab === 'full') renderFullPlain();
}

function renderFullPlain() {
  const box = el('teacherFull');
  if (!fullRows.length) {
    box.innerHTML = '<div class="empty">整节课的文字会按顺序出现在这里，不带时间，像一份干净的讲稿。</div>';
    return;
  }
  box.innerHTML = fullRows.map((r) =>
    `<div class="plain-p${r.speaker === '生' ? ' by-student' : ''}">${U.esc(r.text)}</div>`
  ).join('');
  box.scrollTop = box.scrollHeight;
}

function updateStreamLayout() {
  const count = [...el('teacherLog').children].filter((n) => n.classList.contains('kp')).length;
  const scrollOn = count > 10;
  el('streamBody').classList.toggle('scroll-on', scrollOn);
  el('streamTime').hidden = !scrollOn || streamTab !== 'single';
  if (scrollOn) updateStreamTime();
}

function updateStreamTime() {
  const log = el('teacherLog');
  const rows = [...log.children].filter((n) => n.classList.contains('kp'));
  if (!rows.length) { el('streamTime').hidden = true; return; }
  const top = log.scrollTop;
  const first = rows.find((r) => r.offsetTop + r.offsetHeight > top + 4) || rows[rows.length - 1];
  el('streamTime').textContent = `当前 ${first.dataset.time || '00:00'}`;
}

function setStreamTab(tab) {
  streamTab = tab;
  el('tabSingle').classList.toggle('on', tab === 'single');
  el('tabFull').classList.toggle('on', tab === 'full');
  el('teacherLog').hidden = tab !== 'single';
  el('teacherFull').hidden = tab !== 'full';
  el('streamBody').classList.toggle('tab-full', tab === 'full');
  if (tab === 'full') {
    renderFullPlain();
    el('streamTime').hidden = true;
  } else {
    updateStreamLayout();
  }
}

el('tabSingle').onclick = () => setStreamTab('single');
el('tabFull').onclick = () => setStreamTab('full');
if (U.qs('stream') === 'full') setStreamTab('full');
el('teacherLog').addEventListener('scroll', () => {
  if (streamTab === 'single') updateStreamTime();
});
el('btnMind').onclick = () => {
  if (!code) return;
  window.open(`/mindmap?code=${encodeURIComponent(code)}`, '_blank');
};
el('btnReview').onclick = () => {
  if (!code) return;
  window.open(`/review?code=${encodeURIComponent(code)}`, '_blank');
};

function addItem(item) {
  if (!item || !item.id || seenItems.has(item.id)) return;
  seenItems.add(item.id);
  itemCache.set(item.id, item);
  addFullItem(item);
  pushLive(item.text || item.display || '');
  const prev = el('teacherLog').querySelector('.empty');
  if (prev) prev.remove();

  if (item.importance >= 2 && item.speaker !== '生') {
    if (el('keypoints').querySelector('.empty')) el('keypoints').innerHTML = '';
    const kp = document.createElement('div');
    kp.className = `kp l${item.importance}`;
    kp.dataset.id = item.id;
    kp.innerHTML = itemInner(item, false);
    el('keypoints').prepend(kp);
    bindFix(kp);
    bindLabel(kp);
    while (el('keypoints').children.length > 24) el('keypoints').lastChild.remove();
  }

  const row = document.createElement('div');
  row.className = `kp l${item.importance}`;
  row.dataset.id = item.id;
  row.dataset.time = item.time || '';
  row.innerHTML = itemInner(item, true);
  el('teacherLog').prepend(row);
  bindFix(row);
  bindLabel(row);
  while (el('teacherLog').children.length > 80) el('teacherLog').lastChild.remove();
  updateStreamLayout();

  if (item.time) el('clockPill').textContent = item.time;
  setStageText(item);
}

function setStageText(item) {
  if (!item || !caption) return;
  const label = item.speaker === '生' ? '同学：' : (item.speaker === '他' ? '其他人：' : '');
  const text = item.redacted ? '（个人信息，已过滤）' : item.text;
  caption.innerHTML = `<span class="cap-time">${item.time || ''}</span>${U.esc(label + text)}`;
}

function updateItem(item, reason) {
  if (!item || !item.id) return;
  document.querySelectorAll(`[data-id="${item.id}"]`).forEach((node) => {
    const isLog = node.parentElement && node.parentElement.id === 'teacherLog';
    node.innerHTML = itemInner(item, isLog);
    if (isLog) node.dataset.time = item.time || '';
    bindFix(node);
    bindLabel(node);
  });
  addFullItem(item);
  if (reason === 'voice') {
    el('stageHint').textContent = '这一段声纹不像老师，已标为「可能非老师」';
  }
}

function renderStats() {
  const s = stats || {};
  const c = s.counts || s;
  const m = s.metrics || {};
  el('stats').innerHTML = `
    <div class="mini-row"><span>在线学生</span><b>${s.online ?? ((s.students && s.students.length) || 0)}</b></div>
    <div class="mini-row"><span>已处理条目</span><b>${c.items ?? 0}</b></div>
    <div class="mini-row"><span>重点条目</span><b>${c.keypoints ?? 0}</b></div>
    <div class="mini-row"><span>待办 / 考点</span><b>${c.todos ?? 0}</b></div>
    <div class="mini-row"><span>疑问</span><b>${c.questions ?? 0}</b></div>
    <div class="mini-row"><span>术语</span><b>${c.terms ?? 0}</b></div>
    <div class="mini-row"><span>隐私过滤</span><b>${m.privacy_dropped ?? 0}</b></div>
    <div class="mini-row"><span>延迟 P50 / P90</span><b>${m.latency_p50_ms ?? 0} / ${m.latency_p90_ms ?? 0} ms</b></div>
    <div class="mini-row"><span>首字 P50 / P90</span><b>${m.first_char_p50_ms ?? 0} / ${m.first_char_p90_ms ?? 0} ms</b></div>
    <div class="mini-row"><span>学生指令成功率</span><b>${m.command_ok_rate == null ? '—' : Math.round(m.command_ok_rate * 100) + '%'}</b></div>
    <div class="mini-row"><span>学生入口</span><b><a href="/student?code=${code}" target="_blank">/student?code=${code}</a></b></div>`;
  if (m.latency_p50_ms) el('latPill').textContent = `延迟 ${m.latency_p50_ms}ms`;
}

function setHotwords(list) {
  hotwordList = list || [];
  const box = el('hotChips');
  box.innerHTML = '';
  if (!hotwordList.length) { box.innerHTML = '<span class="empty" style="font-size:12px">暂无热词</span>'; return; }
  hotwordList.slice(0, 24).forEach((w) => {
    const s = document.createElement('span');
    s.textContent = w;
    box.appendChild(s);
  });
}

// -------------------------------------------------------------- 麦克风与状态
const MIC_KEY = 'ct_mic_opts';
let micOpts = Object.assign({}, (window.MicKit && window.MicKit.defaults) || {}, (() => {
  try { return JSON.parse(localStorage.getItem(MIC_KEY) || '{}'); } catch (e) { return {}; }
})());

async function ensureMic() {
  if (mic) return;
  mic = await window.createMic((buf) => {
    if (ws && ws.readyState === 1) ws.send(buf);
  }, micOpts);
  // 采集健康度：开麦 2 秒后报一次真实采样率与丢帧，课堂中途换设备也能看见
  setTimeout(() => {
    try { if (mic) reportCapture(mic.stats()); } catch (e) {}
  }, 2000);
}

// 中途插拔耳机 / 换 USB 麦：不是掉线，但声音会突然变远，必须让人知道
let unwatchDevices = null;
function watchMicDevices() {
  if (unwatchDevices || !window.MicKit || !window.MicKit.watch) return;
  unwatchDevices = window.MicKit.watch(async () => {
    el('stageHint').textContent = '检测到麦克风设备变化，正在重新打开…';
    if (mic) { try { mic.close(); } catch (e) {} mic = null; }
    await loadMicDevices();
    if (live) {
      try { await ensureMic(); el('stageHint').textContent = '已切到新的输入设备'; }
      catch (e) { el('stageHint').textContent = '新设备打不开，请点「麦克风」重新选择'; }
    }
  });
}

function updateLive() {
  el('micDot').classList.toggle('on', live);
  el('stageHint').textContent = live ? '正在听' : '未开始';
  el('btnStart').disabled = live;
  el('btnPause').disabled = !live;
  el('btnStop').disabled = !live;
}

el('btnStart').onclick = async () => {
  try {
    await ensureMic();
  } catch (e) {
    el('stageHint').textContent = '麦克风不可用，请检查浏览器授权';
    return;
  }
  ws.send(JSON.stringify({ type: 'start' }));
  live = true;
  updateLive();
  if (caption.querySelector('.placeholder')) caption.innerHTML = '';
};

el('btnPause').onclick = () => {
  if (mic) { mic.close(); mic = null; }
  ws.send(JSON.stringify({ type: 'pause' }));
  live = false;
  updateLive();
  el('stageHint').textContent = '已暂停';
};

el('btnStop').onclick = () => {
  if (mic) { mic.close(); mic = null; }
  ws.send(JSON.stringify({ type: 'stop' }));
  live = false;
  updateLive();
};

el('btnReplay').onclick = async () => {
  await fetch(`/api/sessions/${code}/replay?token=${encodeURIComponent(token)}`, { method: 'POST' });
  el('stageHint').textContent = '演练中（不经过麦克风）';
};

// 记录开关：老师说到敏感内容时一键停记，字幕照常上屏但不进笔记
let fastMode = true;
el('btnRecord').onclick = () => {
  recording = !recording;
  setRecording(recording);
  if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'record', on: recording }));
};
el('btnFast').onclick = () => {
  fastMode = !fastMode;
  el('btnFast').textContent = fastMode ? '低延迟 开' : '低延迟 关';
  if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'tune', fast: fastMode }));
};
el('btnLang').onclick = () => {
  const next = lang === 'off' ? 'en' : (lang === 'en' ? 'ja' : 'off');
  lang = next;
  updateLangBtn();
  applyTranslations();
  if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'set_lang', lang: next }));
};

// 笔记下载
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

// 全文导出：从第一句到最后一句，含被压掉的口语
el('btnFullTxt').onclick = () => {
  const a = document.createElement('a');
  a.href = `/api/sessions/${code}/transcript?fmt=txt`;
  a.download = `课堂全文-${code}.txt`;
  a.click();
};

// 热词
el('btnHot').onclick = () => {
  el('hotMask').classList.add('show');
  el('hotText').value = hotwordList.join('、');
};
el('hotCancel').onclick = () => el('hotMask').classList.remove('show');
el('hotSave').onclick = async () => {
  const material = el('hotText').value;
  await fetch(`/api/sessions/${code}/hotwords`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ material }),
  });
  el('hotMask').classList.remove('show');
};

// -------------------------------------------------------------- 控制台动作
el('quizGo').onclick = () => {
  const q = el('quizQ').value.trim();
  const opts = ['quizA', 'quizB', 'quizC', 'quizD']
    .map((id) => el(id).value.trim()).filter(Boolean);
  if (!q || opts.length < 2 || !ws || ws.readyState !== 1) { el('quizQ').focus(); return; }
  ws.send(JSON.stringify({ type: 'start_quiz', question: q, options: opts }));
};

el('quizClose').onclick = () => {
  const pick = prompt('正确答案是第几个？（1/2/3…，留空表示不计答案）', '');
  if (pick === null) return;
  const correct = pick.trim() === '' ? null : Number(pick.trim()) - 1;
  ws.send(JSON.stringify({ type: 'close_quiz', correct }));
};

el('slideGo').onclick = sendSlide;

el('hwGo').onclick = () => {
  const text = el('hwText').value.trim();
  if (!text) { el('hwText').focus(); return; }
  ws.send(JSON.stringify({ type: 'homework', text, due: el('hwDue').value.trim() }));
  el('hwText').value = '';
  el('hwDue').value = '';
};

el('attCsv').onclick = () => {
  const a = document.createElement('a');
  a.href = `/api/sessions/${code}/attendance.csv`;
  a.download = `出勤-${code}.csv`;
  a.click();
};

// -------------------------------------------------------------- 班级公告
function sendAnnounce() {
  const t = el('announceInput').value.trim();
  if (!t || !ws || ws.readyState !== 1) return;
  ws.send(JSON.stringify({ type: 'announce', text: t }));
}
el('announceGo').onclick = sendAnnounce;
el('announceInput').onkeydown = (e) => { if (e.key === 'Enter') sendAnnounce(); };
el('btnClearHands').onclick = () => {
  if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'clear_hands' }));
};

// -------------------------------------------------------------- 课堂库
function openLibrary() {
  el('libMask').classList.add('show');
  el('libList').innerHTML = '<div class="empty">还在加载…</div>';
  fetch(`/api/sessions?token=${encodeURIComponent(token)}`)
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
    .then((d) => renderLibrary(d.sessions || []))
    .catch((e) => { el('libList').innerHTML = `<div class="empty">读不到课堂库：${U.esc(e.message)}</div>`; });
}

function renderLibrary(rows) {
  const box = el('libList');
  if (!rows.length) {
    box.innerHTML = '<div class="empty">还没有保存过的课堂。创建一堂课，结束后它就会出现在这里。</div>';
    return;
  }
  box.innerHTML = '';
  rows.forEach((r) => {
    const row = document.createElement('div');
    row.className = 'lib-row' + (r.code === code ? ' on' : '');
    const state = r.status === 'live' ? '正在上' : (r.status === 'ended' ? '已结束' : '未开始');
    const meta = [`课程码 ${r.code}`, state, `${r.items} 条`, `重点 ${r.keypoints}`];
    if (r.members) meta.push(`${r.members} 人`);
    if (r.courseware) meta.push(`课件 ${r.courseware} 页`);
    row.innerHTML = `<div class="lib-main"><div class="lib-title">${U.esc(r.title)}</div>
      <div class="lib-meta">${meta.map((m) => `<span>${U.esc(m)}</span>`).join('')}</div></div>`;
    const acts = document.createElement('div');
    acts.className = 'lib-acts';
    const open = document.createElement('button');
    open.className = 'ghost tiny';
    open.textContent = r.code === code ? '当前课堂' : '打开';
    open.disabled = r.code === code || !r.token;
    open.onclick = () => {
      if (!r.token) return;
      location.href = `/teacher?code=${r.code}&token=${encodeURIComponent(r.token)}`;
    };
    const del = document.createElement('button');
    del.className = 'ghost tiny danger';
    del.textContent = '删除';
    del.onclick = async () => {
      if (!confirm(`删掉《${r.title}》？这节课的字幕、术语、复习页都会一起消失。`)) return;
      const res = await fetch(`/api/sessions/${r.code}?token=${encodeURIComponent(token)}`, { method: 'DELETE' });
      if (!res.ok) { alert(`删除失败：HTTP ${res.status}`); return; }
      if (r.code === code) { location.href = '/teacher'; return; }
      openLibrary();
    };
    acts.appendChild(open);
    acts.appendChild(del);
    row.appendChild(acts);
    box.appendChild(row);
  });
}

el('btnLib').onclick = openLibrary;
el('libClose').onclick = () => el('libMask').classList.remove('show');
el('libMask').onclick = (e) => { if (e.target === el('libMask')) el('libMask').classList.remove('show'); };

// -------------------------------------------------------------- 模型设置（本地优先，没模型走 API）
function modelFormPayload() {
  const body = {
    mode: el('modelMode').value,
    base_url: el('modelBase').value.trim(),
    model: el('modelName').value.trim(),
  };
  const key = el('modelKey').value.trim();
  if (key) body.api_key = key;       // 留空表示保留已保存的 Key
  return body;
}

function renderModelConfig(d) {
  el('modelMode').value = d.mode || 'auto';
  el('modelBase').value = d.base_url || '';
  el('modelName').value = d.model || '';
  el('modelKey').value = '';
  el('modelKeyState').textContent = d.key_set ? '已保存（留空不改）' : '未保存';
  if (d.mode === 'ollama') {
    el('modelStatus').textContent = `本地 ${d.local_model || 'Ollama'}`;
  } else if (d.mode === 'api') {
    el('modelStatus').textContent = d.api_ready ? `API ${d.model}` : 'API 未配置完整';
  } else {
    el('modelStatus').textContent = d.local_enabled
      ? `自动 · 本地 ${d.local_model}` + (d.api_ready ? ` / API ${d.model}` : ' / API 未配置')
      : `自动 · 本地不可用` + (d.api_ready ? ` / API ${d.model}` : ' / API 未配置');
  }
}

function loadModelConfig() {
  fetch(`/api/sessions/${code}/llm/config?token=${encodeURIComponent(token)}`)
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
    .then(renderModelConfig)
    .catch((e) => { el('modelHint').textContent = `读不到模型设置：${e.message}`; });
}

function openModel() {
  el('modelMask').classList.add('show');
  el('modelHint').textContent = '本地模型优先；API 只在你保存后生效。';
  loadModelConfig();
}

function saveModel() {
  el('modelSave').disabled = true;
  el('modelHint').textContent = '保存中…';
  fetch(`/api/sessions/${code}/llm/config?token=${encodeURIComponent(token)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(modelFormPayload()),
  })
    .then(async (r) => {
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      renderModelConfig(d);
      el('modelHint').textContent = '已保存。下一条润色/翻译会按新设置走。';
    })
    .catch((e) => { el('modelHint').textContent = `保存失败：${e.message}`; })
    .finally(() => { el('modelSave').disabled = false; });
}

function testModel() {
  el('modelTest').disabled = true;
  el('modelHint').textContent = '正在测试 API…';
  fetch(`/api/sessions/${code}/llm/test?token=${encodeURIComponent(token)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(modelFormPayload()),
  })
    .then(async (r) => {
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      if (!d.ok) throw new Error(d.error || '连接失败');
      el('modelHint').textContent = `连接成功：${d.provider} · ${d.latency_ms} ms · 返回「${d.sample || ''}」`;
    })
    .catch((e) => { el('modelHint').textContent = `测试失败：${e.message}`; })
    .finally(() => { el('modelTest').disabled = false; });
}

el('btnModel').onclick = openModel;
el('modelSave').onclick = saveModel;
el('modelTest').onclick = testModel;
el('modelClose').onclick = () => el('modelMask').classList.remove('show');
el('modelMask').onclick = (e) => { if (e.target === el('modelMask')) el('modelMask').classList.remove('show'); };

if (code) {
  // 先用一次 HTTP 把已有内容铺上，WebSocket 慢或断线时页面不至于空着
  fetch(`/api/sessions/${code}/state`)
    .then((r) => (r.ok ? r.json() : null))
    .then((d) => {
      if (!d) return;
      bootstrap(d);
    })
    .catch(() => {});
  connect();
}

function bootstrap(d) {
  if (!d.snapshot || d.snapshot.code !== code) return;
  el('className').textContent = d.snapshot.title;
  el('codePill').style.display = '';
  el('codePill').textContent = `课程码 ${code}`;
  stats = d.snapshot;
  renderStats();
  (d.items || []).forEach(addItem);
  if (d.snapshot.roster) renderRoster(d.snapshot.roster);
  (d.snapshot.wall || []).forEach(addWall);
  (d.snapshot.announces || []).forEach(addAnnounce);
  if (d.snapshot.quiz) renderQuiz(d.snapshot.quiz);
  if (d.snapshot.slide) renderSlide(d.snapshot.slide);
  if (d.courseware) renderCourseware(d.courseware);
  (d.snapshot.homework || []).forEach(addHomework);
  if (d.snapshot.digest) renderDigest(d.snapshot.digest);
  if (d.snapshot.feedback) renderFeedback(d.snapshot.feedback);
  if (d.snapshot.slide_stats) renderSlideStats(d.snapshot.slide_stats);
  if (d.snapshot.recording === false) setRecording(false);
  lang = d.snapshot.lang || 'off';
  updateLangBtn();
  applyTranslations();
  closing = d.snapshot.closing || null;
  if (closing && d.snapshot.status === 'ended') showClosing(closing);
  setHotwords(d.hotwords || []);
  el('btnHot').style.display = '';
  if (d.snapshot.status === 'ended') el('btnNote').style.display = '';
}

// -------------------------------------------------------------- 任务日历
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
  const status = e.status === 'pending' ? '待确认' : (e.status === 'open' ? '点名中' : '');
  const due = e.due || (e.due_date ? e.due_date.slice(5) : '');
  return `<button class="cal-item ${U.esc(e.status)} ${U.esc(e.kind)}" data-anchor="${U.esc(e.anchor || '')}" data-ref="${U.esc(e.ref || '')}">
    <div class="ci-top"><span class="ci-kind">${label}</span><span class="ci-status">${status}</span></div>
    <div>${U.esc((e.text || e.title || '').slice(0, 42))}</div>
    ${due ? `<div class="ci-status">截止 ${U.esc(due)}</div>` : ''}
  </button>`;
}

function renderCalendar(d) {
  calendar = d;
  calWeek = d.week_start || '';
  el('calRange').textContent = `${d.week_start.slice(5).replace('-', '/')} — ${d.week_end.slice(5).replace('-', '/')}`;
  const counts = d.counts || {};
  el('calCount').textContent = `共 ${counts.total || 0} 条 · 待确认 ${counts.pending || 0} · 待定 ${counts.undated || 0}`;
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
  const q = week ? `?week=${encodeURIComponent(week)}&token=${encodeURIComponent(token)}`
    : `?token=${encodeURIComponent(token)}`;
  fetch(`/api/sessions/${code}/calendar${q}`)
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
    .then(renderCalendar)
    .catch((e) => { el('calGrid').innerHTML = `<div class="empty">读不到任务日历：${U.esc(e.message)}</div>`; });
}

el('calPrev').onclick = () => calMove(-7);
el('calNext').onclick = () => calMove(7);
el('calNow').onclick = () => { calWeek = ''; loadCalendar(''); };
el('calGrid').addEventListener('click', (e) => {
  const b = e.target.closest('.cal-item');
  if (b) jumpToItem(b.dataset.anchor, b.dataset.ref);
});
el('calUndated').addEventListener('click', (e) => {
  const b = e.target.closest('.cal-item');
  if (b) jumpToItem(b.dataset.anchor, b.dataset.ref);
});

async function jumpToItem(id, ref) {
  if (!id) {
    el('stageHint').textContent = '这条任务没有关联原话（可能是手动补录的）。';
    return;
  }
  let item = itemCache.get(id);
  if (!item) {
    try {
      const r = await fetch(`/api/sessions/${code}/item/${encodeURIComponent(id)}`);
      if (!r.ok) throw new Error('这一句已经不在课堂里了');
      item = await r.json();
      addItem(item);
    } catch (e) {
      el('stageHint').textContent = e.message;
      return;
    }
  }
  const row = el('teacherLog').querySelector(`[data-id="${id}"]`);
  if (row) {
    row.scrollIntoView({ behavior: 'smooth', block: 'center' });
    row.classList.remove('hl-item');
    void row.offsetWidth;
    row.classList.add('hl-item');
    setTimeout(() => row.classList.remove('hl-item'), 2200);
  }
}

// -------------------------------------------------------------- 下课纪要
let closingShownAt = 0;

function showClosing(c) {
  if (!c) return;
  if (closingShownAt && closingShownAt === c.generated_at) return;
  closingShownAt = c.generated_at || Date.now();
  closing = c;
  el('closeMeta').textContent = `${c.date} · 时长 ${U.fmtClock(c.clock || 0)} · 自动生成，内容只来自本节字幕`;
  el('closeSummary').textContent = c.summary || '这一节没有形成明确重点，建议看全文回放。';
  const tasks = (c.tasks || []);
  el('closeTasks').innerHTML = tasks.length
    ? tasks.map((t) => {
      const label = { homework: '作业', quiz: '随堂任务', rollcall: '点名' }[t.kind] || '任务';
      return `<div class="close-task">
        <div class="ct-top"><span class="tag kind-${U.esc(t.kind)}">${label}</span><b>${U.esc(t.title || label)}</b>
        ${t.anchor ? `<button class="ghost tiny" data-jump="${U.esc(t.anchor)}">回放</button>` : ''}</div>
        <div>${U.esc(t.text || '')}${t.due ? ` · 截止 ${U.esc(t.due)}` : ''}</div>
      </div>`;
    }).join('')
    : '<div class="empty">这一节没有发布作业或随堂任务。</div>';
  el('closeTasks').querySelectorAll('[data-jump]').forEach((b) => {
    b.onclick = () => { el('closeMask').classList.remove('show'); jumpToItem(b.dataset.jump); };
  });
  el('closeAtt').textContent = c.attendance
    ? `已到 ${c.attendance.checked} / ${c.attendance.total} 人${c.attendance.names && c.attendance.names.length ? '：' + c.attendance.names.join('、') : ''}`
    : '';
  el('closeDl').href = `/api/sessions/${code}/closing?fmt=md`;
  el('closeDl').setAttribute('download', `结课纪要-${code}.md`);
  el('closeMask').classList.add('show');
}

el('closeOk').onclick = () => el('closeMask').classList.remove('show');
el('closeCopy').onclick = async () => {
  try {
    const r = await fetch(`/api/sessions/${code}/closing?fmt=md`);
    const text = await r.text();
    await navigator.clipboard.writeText(text);
    el('closeCopy').textContent = '已复制';
    setTimeout(() => { el('closeCopy').textContent = '复制纪要'; }, 1600);
  } catch (e) {
    el('closeCopy').textContent = '复制失败，请用下载';
  }
};

/* =====================================================================
   语音交互前端：麦克风自检 / 固定语音指令 / 待核对 / 原声回放
   这一块只做"让人能用"，判断都在后端：命令识别、置信度、切句都在服务里。
   ===================================================================== */

// ---------------------------------------------------------------- 原声回放
let clipPlayer = null;
function playClip(url) {
  if (!url) return;
  try {
    if (clipPlayer) { clipPlayer.pause(); }
    clipPlayer = new Audio(url);
    clipPlayer.play().catch(() => {
      el('stageHint').textContent = '这段原声还不能播（可能没录到或已被清理）';
    });
  } catch (e) { /* 老浏览器不支持 Audio，不影响字幕 */ }
}
document.addEventListener('click', (e) => {
  const b = e.target.closest && e.target.closest('.play-btn');
  if (!b) return;
  e.stopPropagation();
  playClip(b.dataset.audio);
});

// ---------------------------------------------------------------- 麦克风自检
let monitor = null;
let monitorOn = false;

function micOptionsFromUI() {
  return {
    deviceId: el('micDevice').value || '',
    echoCancellation: el('micEC').checked,
    noiseSuppression: el('micNS').checked,
    autoGainControl: el('micAGC').checked,
    adaptive: el('micAdapt') ? el('micAdapt').checked : true,
    gain: 1.0,
  };
}

async function loadMicDevices() {
  const sel = el('micDevice');
  sel.innerHTML = '<option value="">系统默认</option>';
  try {
    const list = await window.MicKit.list();
    list.forEach((d) => {
      const o = document.createElement('option');
      o.value = d.id;
      o.textContent = d.label;
      sel.appendChild(o);
    });
  } catch (e) { /* 没有权限时只能列默认设备 */ }
  sel.value = micOpts.deviceId || '';
}

function paintLevel(level) {
  el('micBar').style.width = `${Math.round(Math.min(1, level) * 100)}%`;
}

async function startMonitor() {
  if (monitorOn) return;
  try {
    monitor = await window.createMic(() => {}, Object.assign({}, micOptionsFromUI(), {
      onLevel: paintLevel,
    }));
    monitorOn = true;
    el('micLiveHint').textContent = '正在监听电平：说一句话，绿色条应该大幅跳动。';
  } catch (e) {
    el('micLiveHint').textContent = '打开麦克风失败：检查浏览器地址栏的麦克风权限。';
  }
}

function stopMonitor() {
  if (monitor) monitor.close();
  monitor = null;
  monitorOn = false;
  paintLevel(0);
}

function renderProbe(r) {
  // 新接口回的是"逐项三态"，老接口回的是单结论：两种都画得出来
  if (r.checks && r.checks.length) {
    const level = r.level || (r.ok ? 'green' : 'yellow');
    el('micState').textContent = r.label || '校准完成';
    el('micState').className = 'hint mic-' + (level === 'green' ? 'ok' : (level === 'yellow' ? 'warn' : 'bad'));
    const rows = r.checks.map((c) => `
      <div class="mic-check ${c.state}">
        <span class="dot"></span><b>${U.esc(c.name)}</b>
        <em>${U.esc(c.value)}</em>
        <p>${U.esc(c.hint)}</p>
      </div>`).join('');
    const m = r.metrics || {};
    el('micResult').innerHTML = `
      <div class="mic-verdict ${level}">${U.esc(r.label || '')}</div>
      <div class="mic-checks">${rows}</div>
      <div class="mic-kv">
        <span>底噪 <b>${m.noise_db ?? '—'} dB</b></span>
        <span>说话 <b>${m.speech_db ?? '—'} dB</b></span>
        <span>信噪比 <b>${m.snr_db ?? '—'} dB</b></span>
        <span>削波 <b>${((m.clip_ratio || 0) * 100).toFixed(2)}%</b></span>
        <span>啸叫 <b>${Math.round((m.howl_ratio || 0) * 100)}%</b></span>
      </div>`;
    return;
  }
  const cls = r.ok ? 'mic-ok' : (r.verdict === 'low' || r.verdict === 'noisy' ? 'mic-warn' : 'mic-bad');
  el('micState').textContent = r.label || (r.ok ? '可以上课' : '需要注意');
  el('micState').className = 'hint ' + cls;
  const kv = [
    ['信噪比', `${r.snr_db ?? '—'} dB`],
    ['底噪', `${r.noise_db ?? '—'} dB`],
    ['语音', `${r.speech_db ?? '—'} dB`],
    ['削波', `${((r.clip_ratio || 0) * 100).toFixed(2)}%`],
    ['有声占比', `${Math.round((r.voiced_ratio || 0) * 100)}%`],
    ['时长', `${r.seconds ?? 0}s`],
  ];
  el('micResult').innerHTML = `
    <div class="${cls}">${U.esc(r.label || '')}</div>
    <ul class="mic-advice">${(r.advice || []).map((a) => `<li>${U.esc(a)}</li>`).join('')}</ul>
    <div class="mic-kv">${kv.map(([k, v]) => `<span>${k} <b>${v}</b></span>`).join('')}</div>`;
}

async function runProbe() {
  // 10 秒校准：前 3 秒安静测底噪，后 7 秒朗读测音量/削波/啸叫
  const btn = el('micProbe');
  const QUIET = 3, TALK = 7;
  btn.disabled = true;
  stopMonitor();
  const stage = el('micResult');
  try {
    btn.textContent = `请安静 ${QUIET} 秒…`;
    stage.innerHTML = '<div class="hint">保持安静，正在测本底噪声…</div>';
    const q = await window.MicKit.capture(QUIET, micOptionsFromUI());
    btn.textContent = `请朗读 ${TALK} 秒…`;
    stage.innerHTML = '<div class="hint mic-warn">现在请对着麦克风朗读一句话，例如「今天我们讲三个重点」。</div>';
    const t = await window.MicKit.capture(TALK, micOptionsFromUI());
    btn.textContent = '分析中…';
    const buf = new Uint8Array(q.buffer.byteLength + t.buffer.byteLength);
    buf.set(new Uint8Array(q.buffer), 0);
    buf.set(new Uint8Array(t.buffer), q.buffer.byteLength);
    const res = await fetch(`/api/audio/calibrate?quiet_seconds=${QUIET}&talk_seconds=${TALK}`
      + `&ec=${micOptionsFromUI().echoCancellation ? 1 : 0}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: buf,
    });
    const data = await res.json();
    renderProbe(data || {});
    const drops = (q.dropped || 0) + (t.dropped || 0);
    if (drops > 3) {
      stage.innerHTML += `<div class="hint mic-warn" style="margin-top:8px">浏览器丢了 ${drops} 块音频（约 ${(drops * 0.1).toFixed(1)} 秒），可能是 CPU 忙或页面在后台。</div>`;
    }
    // 采集参数一起报给后端：换设备、掉采样率、丢块都要留痕
    reportCapture(q, t);
  } catch (e) {
    stage.innerHTML = `<div class="mic-bad">校准失败：${U.esc(e.message || e)}</div>`;
  }
  btn.disabled = false;
  btn.textContent = '开始 10 秒校准';
  startMonitor();
}

let lastCaptureAt = 0;
function reportCapture(...parts) {
  const now = Date.now();
  if (now - lastCaptureAt < 5000) return;
  lastCaptureAt = now;
  const st = parts[parts.length - 1] || {};
  const opts = micOptionsFromUI();
  fetch(`/api/sessions/${encodeURIComponent(code)}/capture`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      captureRate: st.captureRate || 0,
      drops: parts.reduce((n, p) => n + (p.dropped || 0), 0),
      seconds: parts.reduce((n, p) => n + (p.seconds || 0), 0),
      device: st.device || '',
      echoCancellation: !!opts.echoCancellation,
      noiseSuppression: !!opts.noiseSuppression,
      autoGainControl: !!opts.autoGainControl,
    }),
  }).catch(() => {});
}

el('btnMic').onclick = async () => {
  el('micMask').classList.add('show');
  // 把上次保存的开关回填到面板，否则界面和后端真实策略会对不上
  el('micEC').checked = !!micOpts.echoCancellation;
  el('micNS').checked = !!micOpts.noiseSuppression;
  el('micAGC').checked = !!micOpts.autoGainControl;
  if (el('micAdapt')) el('micAdapt').checked = micOpts.adaptive !== false;
  await loadMicDevices();
  startMonitor();
};
el('micClose').onclick = () => { el('micMask').classList.remove('show'); stopMonitor(); };
el('micProbe').onclick = runProbe;

// 声纹注册：课前读满 10 秒，之后上课判定"老师 / 未知访客 / 多人抢话"
if (el('micEnroll')) {
  el('micEnroll').onclick = async () => {
    const btn = el('micEnroll');
    const box = el('micResult');
    btn.disabled = true;
    stopMonitor();
    try {
      btn.textContent = '请连续朗读 10 秒…';
      box.innerHTML = '<div class="hint mic-warn">请对着麦克风连续朗读 10 秒（随便读一段课件即可），中间不要停。</div>';
      const cap = await window.MicKit.capture(10, micOptionsFromUI());
      btn.textContent = '注册中…';
      const res = await fetch(`/api/sessions/${encodeURIComponent(code)}/speaker/enroll`
        + `?token=${encodeURIComponent(token || '')}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: cap.buffer,
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.detail || data.message || '注册失败');
      box.innerHTML = `<div class="mic-verdict green">声纹已注册（${data.seconds}s，${data.windows || 1} 个窗口）</div>
        <div class="hint">${U.esc(data.advice || '')}</div>`;
      reportCapture(cap);
    } catch (e) {
      box.innerHTML = `<div class="mic-bad">声纹注册失败：${U.esc(e.message || e)}</div>`;
    }
    btn.disabled = false;
    btn.textContent = '注册老师声纹（10 秒）';
    startMonitor();
  };
}
el('micSave').onclick = () => {
  micOpts = micOptionsFromUI();
  try { localStorage.setItem(MIC_KEY, JSON.stringify(micOpts)); } catch (e) {}
  if (mic) { mic.close(); mic = null; }   // 下次开始上课按新设备与开关重建
  el('micState').textContent = '已保存';
  el('stageHint').textContent = '麦克风设置已保存，下次开课生效';
  el('micMask').classList.remove('show');
  stopMonitor();
};
['micDevice', 'micEC', 'micNS', 'micAGC'].forEach((id) => {
  const node = el(id);
  if (node) node.onchange = async () => { stopMonitor(); await startMonitor(); };
});
if (el('micAdapt')) {
  // 自适应断句是"断句策略"，不是采集参数，改完立刻告诉后端，不用等重新上课
  el('micAdapt').addEventListener('change', () => {
    micOpts = micOptionsFromUI();
    try { localStorage.setItem(MIC_KEY, JSON.stringify(micOpts)); } catch (e) {}
    if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'tune', adaptive: !!el('micAdapt').checked }));
    el('micLiveHint').textContent = el('micAdapt').checked
      ? '自适应断句已开：句子没说完时会多等一会儿，不把一句话切成两半。'
      : '自适应断句已关：固定断句时长，响应更快但长句更容易被切。';
  });
}

// ---------------------------------------------------------------- 语音指令
const CMD_LIST = [
  ['start_class', '开始上课'], ['mark_key', '这是重点'], ['homework', '布置作业'],
  ['rollcall', '开始点名'], ['replay_last', '回看上一句'], ['explain', '解释这个词'],
  ['next_slide', '下一页'], ['prev_slide', '上一页'], ['record_stop', '停一下记录'],
  ['record_start', '继续记录'], ['font_bigger', '字幕大一点'], ['end_class', '下课'],
];
let cmdTalk = null;
let cmdHolding = false;

function renderCmdChips() {
  el('cmdChips').innerHTML = CMD_LIST.map(([intent, label]) =>
    `<button data-intent="${intent}">${label}${['homework', 'rollcall', 'end_class'].includes(intent) ? ' ·需确认' : ''}</button>`).join('');
  el('cmdChips').querySelectorAll('button').forEach((b) => {
    b.onclick = () => {
      if (!ws || ws.readyState !== 1) return;
      ws.send(JSON.stringify({ type: 'voice_run', intent: b.dataset.intent }));
      el('cmdHear').textContent = `已发送：${b.textContent}`;
    };
  });
}

async function ensureCmdTalk() {
  if (cmdTalk) return cmdTalk;
  cmdTalk = new window.HoldTalk((buf) => {
    if (ws && ws.readyState === 1) ws.send(buf);
  }, Object.assign({}, micOpts, { echoCancellation: true }));
  return cmdTalk;
}

async function cmdDown(e) {
  if (e && e.preventDefault) e.preventDefault();
  if (cmdHolding) return;
  cmdHolding = true;
  el('cmdHold').classList.add('on');
  el('cmdState').textContent = '正在听…说完松开';
  try {
    const talk = await ensureCmdTalk();
    await talk.start();
    if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'listen_start' }));
  } catch (err) {
    el('cmdState').textContent = '麦克风打不开，检查权限';
    cmdHolding = false;
    el('cmdHold').classList.remove('on');
  }
}

function cmdUp() {
  if (!cmdHolding) return;
  cmdHolding = false;
  el('cmdHold').classList.remove('on');
  el('cmdState').textContent = '识别中…';
  if (cmdTalk) cmdTalk.stop();
  if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'listen_end' }));
}

function showCmdConfirm(msg) {
  el('cmdConfirm').style.display = '';
  el('cmdConfirmText').innerHTML = `识别为「${U.esc(msg.label || '')}」，要执行吗？`
    + (msg.intent === 'homework'
      ? '<input id="cmdConfirmInput" placeholder="作业内容（可改），例如：习题3.2，下周一交" style="margin-top:8px;width:100%" />'
      : '');
  el('cmdYes').onclick = () => {
    const box = el('cmdConfirmInput');
    ws.send(JSON.stringify({ type: 'voice_confirm', text: box ? box.value.trim() : '' }));
    el('cmdConfirm').style.display = 'none';
  };
  el('cmdNo').onclick = () => {
    ws.send(JSON.stringify({ type: 'voice_cancel' }));
    el('cmdConfirm').style.display = 'none';
  };
}

function renderVoiceCmd(msg) {
  el('cmdState').textContent = '按住说话';
  el('cmdHear').textContent = msg.text ? `听到：${msg.text}` : '没听清。';
  if (!msg.intent || msg.intent === 'unknown') {
    el('cmdHint').textContent = msg.hints || '没听懂，换个说法，或直接点下面的命令。';
    return;
  }
  if (msg.needs_confirm) {
    el('cmdHint').textContent = `${msg.desc || ''}：需要你确认才会生效。`;
    showCmdConfirm(msg);
    return;
  }
  el('cmdHint').textContent = `识别为「${msg.label}」，正在执行…`;
}

function renderVoiceDone(msg) {
  el('cmdState').textContent = '按住说话';
  el('cmdConfirm').style.display = 'none';
  const okMark = msg.ok ? '✓' : '！';
  el('cmdHint').textContent = `${okMark} ${msg.message || (msg.ok ? '已执行' : '没有执行')}`;
  if (msg.message) el('stageHint').textContent = msg.message;
  if (msg.intent === 'start_class') { live = true; updateLive(); }
  if (msg.intent === 'end_class') { live = false; updateLive(); }
  if (msg.intent === 'record_stop' || msg.intent === 'record_start') {
    setRecording(msg.intent === 'record_start');
  }
}

el('btnCmd').onclick = () => {
  el('cmdMask').classList.add('show');
  renderCmdChips();
  el('cmdHint').textContent = '按住下面的大按钮说话；也可以直接点一条命令。';
};
el('cmdClose').onclick = () => {
  if (cmdTalk) cmdTalk.stop();
  cmdHolding = false;
  el('cmdHold').classList.remove('on');
  el('cmdMask').classList.remove('show');
};
el('cmdHold').addEventListener('pointerdown', cmdDown);
el('cmdHold').addEventListener('pointerup', cmdUp);
el('cmdHold').addEventListener('pointerleave', () => { if (cmdHolding) cmdUp(); });
el('cmdHold').addEventListener('pointercancel', () => { if (cmdHolding) cmdUp(); });

// ---------------------------------------------------------------- 待核对
const reviewTips = new Map();

function updateFixBadge() {
  const n = reviewTips.size;
  const btn = el('btnFix');
  if (!btn) return;
  btn.style.display = n ? '' : 'none';
  el('fixCount').textContent = n;
}

async function openFixQueue() {
  el('fixMask').classList.add('show');
  el('fixList').innerHTML = '<div class="empty">正在加载…</div>';
  try {
    const res = await fetch(`/api/sessions/${encodeURIComponent(code)}/review?token=${encodeURIComponent(token)}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    el('fixMeta').textContent = `${data.total} 句待核对 · 已改 ${data.corrected} 句`;
    renderFixRows(data.items || []);
  } catch (e) {
    el('fixList').innerHTML = `<div class="empty">${U.esc(e.message)}</div>`;
  }
}

function renderFixRows(rows) {
  if (!rows.length) {
    el('fixList').innerHTML = '<div class="empty">没有待核对的句子。低置信句会出现在这里。</div>';
    return;
  }
  el('fixList').innerHTML = rows.map((it) => `
    <div class="fix-row" data-id="${it.id}">
      <div class="fix-top">
        <span>${it.time || ''}</span>
        <span class="conf-badge">置信 ${Math.round((it.conf || 0) * 100)}%</span>
        ${(it.suspect || []).map((s) => `<span>${s.reason === 'near_hotword' ? '近音词' : '小声'}：${U.esc(s.text)}</span>`).join('')}
      </div>
      <div class="fix-text">${markSuspect(it.text || '', it.suspect)}</div>
      <div class="fix-acts">
        ${it.audio && it.audio.url ? `<button class="ghost tiny play" data-audio="${U.esc(it.audio.url)}">▶ 听原声</button>` : ''}
        <button class="ghost tiny edit" data-id="${it.id}">改字</button>
      </div>
    </div>`).join('');
  el('fixList').querySelectorAll('.play').forEach((b) => {
    b.onclick = () => playClip(b.dataset.audio);
  });
  el('fixList').querySelectorAll('.edit').forEach((b) => {
    b.onclick = () => {
      const id = b.dataset.id;
      const row = el('fixList').querySelector(`.fix-row[data-id="${id}"] .fix-text`);
      const cur = row ? row.textContent : '';
      const next = prompt('改这一句（只改错字，改动的那一小段会学成热词）', cur);
      if (next === null || !next.trim() || next.trim() === cur) return;
      ws.send(JSON.stringify({ type: 'correct_item', id, text: next.trim() }));
    };
  });
}

el('btnFix').onclick = openFixQueue;
el('fixClose').onclick = () => el('fixMask').classList.remove('show');

// 学生端字幕放大：老师一句话，全班字变大
const fontUpStyle = document.createElement('style');
fontUpStyle.textContent = '.font-up .live3-row{font-size:20px!important}.font-up .stage-text{font-size:24px!important}';
document.head.appendChild(fontUpStyle);
watchMicDevices();


