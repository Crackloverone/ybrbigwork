const TOKEN = localStorage.getItem('ct_token') || '';
let USER = null;
try { USER = JSON.parse(localStorage.getItem('ct_user') || 'null'); } catch (e) { USER = null; }
let classes = [];
let openedClass = null;
let openedClassId = '';
let sessionCourseId = '';
let sessionKind = 'lecture';
let currentDash = null;
let currentAssignments = [];
let currentPlans = [];
let currentNotifications = [];
let openedAssignmentId = '';
let currentAssignment = null;
let examTimer = null;
let questionSeq = 0;

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[c]));

function toast(text) {
  const box = $('toast');
  box.textContent = text;
  box.classList.add('show');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => box.classList.remove('show'), 2400);
}

async function api(path, opt = {}) {
  const headers = Object.assign({}, opt.headers || {});
  headers.Authorization = `Bearer ${TOKEN}`;
  if (opt.body && typeof opt.body === 'object' && !(opt.body instanceof Blob) && !(opt.body instanceof File)) {
    headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(opt.body);
  }
  const res = await fetch(path, Object.assign({}, opt, { headers }));
  const data = await res.json().catch(() => ({}));
  if (res.status === 401) {
    localStorage.removeItem('ct_token');
    localStorage.removeItem('ct_user');
    location.href = '/login';
    throw new Error('请重新登录');
  }
  if (!res.ok) throw new Error(data.detail || `服务器返回 ${res.status}`);
  return data;
}

function fmtDate(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}
function scheduleText(schedule) {
  return (schedule || []).map((s) => `${s.weekday || ''} ${s.start || ''}${s.end ? '-' + s.end : ''}${s.room ? ' · ' + s.room : ''}`.trim()).filter(Boolean).join('；') || '未排课';
}
function roleName(role) { return { student: '学生', teacher: '教师', admin: '管理员' }[role] || role; }
function closeModal(id) { const m = $(id); if (m) m.classList.remove('show'); }

if (!TOKEN) location.href = '/login';
if (!USER) {
  api('/api/auth/me').then((d) => {
    USER = d.user;
    localStorage.setItem('ct_user', JSON.stringify(USER));
    boot();
  }).catch(() => { location.href = '/login'; });
}

document.querySelectorAll('[data-close]').forEach((b) => {
  b.onclick = () => {
    closeModal(b.dataset.close);
    if (b.dataset.close === 'assignmentDetailModal') { clearInterval(examTimer); examTimer = null; }
  };
});
document.querySelectorAll('.modal-mask').forEach((m) => {
  m.addEventListener('click', (e) => { if (e.target === m) m.classList.remove('show'); });
});
$('btnLogout').onclick = async () => {
  try { await api('/api/auth/logout', { method: 'POST' }); } catch (e) { /* 已退出 */ }
  localStorage.removeItem('ct_token');
  localStorage.removeItem('ct_user');
  location.href = '/login';
};

function boot() {
  $('roleTag').textContent = roleName(USER.role);
  $('userPill').innerHTML = `<b>${esc(USER.display_name || USER.username)}</b> · ${esc(roleName(USER.role))}`;
  renderHero();
  loadHealth();
  loadNotifications();
  setInterval(loadNotifications, 60000);
  if (USER.role === 'admin') loadAdmin();
  else loadClasses().then(() => {
    const params = new URLSearchParams(location.search);
    const assignment = params.get('assignment');
    const classId = params.get('class');
    if (assignment) openAssignment(assignment);
    else if (classId) openClass(classId);
  });
}

async function loadHealth() {
  try {
    const d = await api('/api/health');
    const llm = d.llm || {};
    const local = llm.local_enabled;
    const text = llm.api_ready ? `API模型 ${llm.model || ''}` : local ? `本地优先 ${llm.local_model || 'Ollama'}` : '模型未启用';
    $('modelPill').textContent = text;
    $('modelPill').className = 'model-pill' + (llm.api_ready || local ? '' : ' warn');
    $('modelPill').title = [llm.local_url, llm.base_url, llm.model].filter(Boolean).join(' · ');
  } catch (e) {
    $('modelPill').textContent = '模型状态未知';
    $('modelPill').className = 'model-pill warn';
  }
}

async function loadNotifications() {
  try {
    const d = await api('/api/notifications?limit=30');
    currentNotifications = d.items || [];
    $('bellCount').hidden = !d.unread;
    $('bellCount').textContent = d.unread > 99 ? '99+' : d.unread;
    $('notifyList').innerHTML = currentNotifications.length ? currentNotifications.map((n) => `
      <div class="notify-item ${n.read ? '' : 'unread'}" data-nid="${esc(n.id)}" data-link="${esc(n.link || '')}">
        <b>${esc(n.title)}</b><span>${esc(n.body || '')}</span>
        <span>${fmtDate(n.created_at)}</span>
      </div>
    `).join('') : '<div class="empty">还没有通知。</div>';
    document.querySelectorAll('[data-nid]').forEach((el) => el.onclick = () => {
      const n = currentNotifications.find((x) => x.id === el.dataset.nid);
      if (n && !n.read) markNotifications([n.id]);
      if (el.dataset.link) location.href = el.dataset.link;
    });
  } catch (e) { /* 通知失败不挡主流程 */ }
}

async function markNotifications(ids) {
  try {
    await api('/api/notifications/read', { method: 'POST', body: { ids } });
    loadNotifications();
  } catch (e) { toast(e.message); }
}

$('btnBell').onclick = () => { $('notifyPanel').hidden = !$('notifyPanel').hidden; };
$('btnReadAll').onclick = () => markNotifications(null);
document.addEventListener('click', (e) => {
  if (!$('notifyPanel').hidden && !$('notifyPanel').contains(e.target) && e.target !== $('btnBell')) $('notifyPanel').hidden = true;
});

function renderHero() {
  const actions = $('heroActions');
  if (USER.role === 'teacher') {
    $('heroTitle').textContent = '我的班级';
    $('heroSub').textContent = '建班级、排课程、开课次；签到、字幕、作业和课后内容都在同一个班里。';
    actions.innerHTML = '<button class="btn primary" id="btnNewClass">新建班级</button>';
    $('btnNewClass').onclick = () => $('classModal').classList.add('show');
  } else if (USER.role === 'student') {
    $('heroTitle').textContent = '我加入的班级';
    $('heroSub').textContent = '从班级进入课程和课次；签到、三行字幕、上课内容都在这里。';
    actions.innerHTML = '<button class="btn primary" id="btnJoinClass">加入班级</button>';
    $('btnJoinClass').onclick = () => $('joinModal').classList.add('show');
  } else {
    $('heroTitle').textContent = '平台总览';
    $('heroSub').textContent = '账号、班级、课程与知识库的全局状态；不默认展开课堂全文。';
    actions.innerHTML = '<button class="btn ghost" id="btnAdminRefresh">刷新</button>';
    $('btnAdminRefresh').onclick = loadAdmin;
  }
}

async function loadClasses() {
  try {
    const data = await api('/api/classes');
    classes = data.classes || [];
    renderClasses();
    if (openedClassId) {
      const again = classes.find((c) => c.id === openedClassId);
      if (again) await openClass(openedClassId, true);
    }
  } catch (e) { toast(e.message); }
}

function renderClasses() {
  const area = $('classArea');
  const empty = $('emptyArea');
  if (!classes.length) {
    area.innerHTML = '';
    empty.innerHTML = `<div class="card soft" style="margin-top:16px"><div class="empty">${USER.role === 'teacher' ? '还没有班级。点右上角「新建班级」，把邀请码发给学生。' : '还没有加入班级。问老师要 6 位班级邀请码。'}</div></div>`;
    return;
  }
  empty.innerHTML = '';
  area.innerHTML = classes.map((c) => `
    <div class="class-card" data-class="${esc(c.id)}">
      <div class="top">
        <div>
          <h3>${esc(c.name)}</h3>
          <div class="meta">${esc(c.term || '未填学期')} · ${c.members.length} 名学生 · ${c.courses.length} 门课程</div>
        </div>
        <span class="tag blue">${USER.role === 'teacher' ? '我的班' : USER.role === 'admin' ? '平台班级' : '已加入'}</span>
      </div>
      <div class="meta" style="margin-top:10px">${c.courses.slice(0, 3).map((x) => esc(x.name)).join(' · ') || '还没有课程'}</div>
    </div>
  `).join('');
  area.querySelectorAll('[data-class]').forEach((el) => {
    el.onclick = () => openClass(el.dataset.class);
  });
}

async function openClass(classId, keepScroll) {
  try {
    openedClassId = classId;
    const summary = classes.find((c) => c.id === classId);
    const dash = await api(`/api/classes/${classId}/dashboard`);
    const detail = dash.class || summary;
    const courses = await Promise.all((detail.courses || []).map(async (c) => {
      try {
        const full = await api(`/api/courses/${c.id}`);
        return Object.assign({}, c, { sessions: full.sessions || [] });
      } catch (e) { return Object.assign({}, c, { sessions: [] }); }
    }));
    openedClass = Object.assign({}, detail, { courses });
    renderDetail(openedClass, dash);
    if (!keepScroll) $('detail').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (e) { toast(e.message); }
}

function renderDetail(c, dash) {
  currentDash = dash || {};
  $('detail').hidden = false;
  $('detailName').textContent = c.name;
  $('detailMeta').textContent = `${c.teacher ? '教师：' + c.teacher : ''} ${c.term ? '· ' + c.term : ''} · ${c.members.length} 名学生`;
  const actions = $('detailActions');
  if (USER.role === 'teacher') {
    actions.innerHTML = `<span class="invite">班级邀请码 <b>${esc(c.invite_code)}</b></span>
      <button class="btn small ghost" id="btnClassSettings">班级设置</button>`;
    $('btnClassSettings').onclick = () => openClassSettings(c);
  } else {
    actions.innerHTML = `<button class="btn small ghost" id="btnLeaveClass">退出班级</button>`;
    $('btnLeaveClass').onclick = async () => {
      if (!confirm('退出后要重新输入邀请码才能加入，确定？')) return;
      try {
        await api(`/api/classes/${openedClass.id}/leave`, { method: 'POST' });
        openedClassId = '';
        $('detail').hidden = true;
        toast('已退出班级');
        await loadClasses();
      } catch (e) { toast(e.message); }
    };
  }
  $('detailStats').innerHTML = [
    ['学生', c.members.length, '班级成员'],
    ['课次', dash.session_count || 0, '累计课次'],
    ['出勤率', (dash.attendance_rate || 0) + '%', '按已开放签到课次'],
    ['累计时长', `${Math.round((dash.total_minutes || 0) / 60 * 10) / 10}h`, '课堂音频时长'],
  ].map(([label, value, hint]) => `
    <div class="metric"><div class="label">${label}</div><div class="value">${esc(value)}</div><div class="hint">${hint}</div></div>
  `).join('');
  renderCourses(c.courses || []);
  renderMembers(c.members || [], dash);
  renderHistory(dash.sessions || []);
  renderPlans(dash.plans || []);
  renderStudentStats(dash.students || []);
  loadAssignments();
  $('btnNewAssignment').hidden = USER.role !== 'teacher';
  $('btnAddPlan').hidden = USER.role !== 'teacher';
}

function renderCourses(courses) {
  const box = $('courseList');
  const add = USER.role === 'teacher'
    ? `<button class="btn small ghost" id="btnAddCourse" style="margin-bottom:10px">＋ 添加课程</button>` : '';
  box.innerHTML = add + (courses.length ? courses.map((c) => `
    <div class="course-row" data-course="${esc(c.id)}">
      <div class="top">
        <div>
          <h4>${esc(c.name)}</h4>
          <div class="schedule">${esc(scheduleText(c.schedule))}</div>
        </div>
        <div class="row">
          ${USER.role === 'teacher' ? `<button class="btn small primary" data-start="${esc(c.id)}" data-kind="lecture">上课</button>
          <button class="btn small ghost" data-start="${esc(c.id)}" data-kind="exam">考试</button>
          <button class="btn small ghost" data-kb="${esc(c.id)}">知识库</button>` : ''}
        </div>
      </div>
      <div class="sessions">
        ${(c.sessions || []).length ? c.sessions.slice(0, 4).map((s) => sessionLine(s, c.id)).join('') : '<div class="empty" style="padding:6px 0">还没有课次</div>'}
      </div>
    </div>
  `).join('') : '<div class="empty">还没有课程。老师添加课程后，学生就能在这里看到课表和历史课次。</div>');
  const btn = $('btnAddCourse');
  if (btn) btn.onclick = () => {
    $('courseNameInput').value = '';
    $('courseModal').classList.add('show');
  };
  box.querySelectorAll('[data-start]').forEach((b) => {
    b.onclick = () => {
      sessionCourseId = b.dataset.start;
      sessionKind = b.dataset.kind;
      $('sessionModalTitle').textContent = sessionKind === 'exam' ? '开始考试' : '开始上课';
      $('sessionTitleInput').value = '';
      $('sessionModal').classList.add('show');
    };
  });
  box.querySelectorAll('[data-kb]').forEach((b) => {
    b.onclick = () => openKnowledge(b.dataset.kb);
  });
  box.querySelectorAll('[data-session-open]').forEach((b) => {
    b.onclick = () => openLiveSession(b.dataset.sessionOpen);
  });
  box.querySelectorAll('[data-session-content]').forEach((b) => {
    b.onclick = () => openContent(b.dataset.sessionContent);
  });
}

function sessionLine(s, courseId) {
  const ended = !!s.ended_at;
  return `<div class="session-line">
    <span class="tag ${ended ? '' : 'green'}">${s.kind === 'exam' ? '考试' : '上课'}${ended ? ' · 已结束' : ' · 进行中'}</span>
    <b>${esc(s.title || '未命名')}</b>
    <span>${fmtDate(s.started_at)}</span>
    <span class="actions">
      ${USER.role === 'student' && !ended ? `<button class="btn small primary" data-session-open="${esc(s.session_code)}">进入课堂</button>` : ''}
      ${USER.role === 'teacher' && !ended ? `<button class="btn small primary" data-session-open="${esc(s.session_code)}">进入上课页</button>` : ''}
      <button class="btn small ghost" data-session-content="${esc(s.session_code)}">上课内容</button>
    </span>
  </div>`;
}

function renderMembers(members, dash) {
  $('memberHint').textContent = `${members.length} 人`;
  const box = $('memberList');
  const pending = (openedClass && openedClass.pending_requests) || [];
  const pendingHtml = USER.role === 'teacher' && pending.length ? pending.map((r) => `
    <div class="session-line"><b>${esc(r.display_name || r.username)}</b><span>@${esc(r.username)}</span>
      <span class="tag orange">待审批</span>
      <span class="actions"><button class="btn small primary" data-join-ok="${esc(r.id)}">通过</button><button class="btn small danger" data-join-no="${esc(r.id)}">拒绝</button></span></div>
  `).join('') : '';
  if (!members.length && !pendingHtml) {
    box.innerHTML = '<div class="empty">还没有学生加入。把邀请码发出去即可。</div>';
    return;
  }
  const recent = (dash && dash.recent_attendance) || [];
  box.innerHTML = pendingHtml + members.map((m) => {
    const att = recent.find((r) => r.student_id === m.id) || {};
    const status = att.status ? `${statusLabel(att.status)} ${fmtDate(att.updated_at)}` : '暂无考勤';
    return `<div class="session-line"><b>${esc(m.display_name || m.username)}</b><span>@${esc(m.username)}</span>
      <span class="tag ${att.status === 'present' ? 'green' : att.status === 'absent' ? 'red' : ''}">${esc(status)}</span>
      ${USER.role === 'teacher' ? `<span class="actions"><button class="btn small ghost" data-member-remove="${esc(m.id)}">移出</button></span>` : ''}
    </div>`;
  }).join('');
  if (USER.role === 'teacher') {
    box.querySelectorAll('[data-member-remove]').forEach((b) => b.onclick = async () => {
      if (!confirm('确定把这位同学移出班级？')) return;
      try {
        await api(`/api/classes/${openedClass.id}/members/${b.dataset.memberRemove}`, { method: 'DELETE' });
        toast('已移出');
        await openClass(openedClass.id, true);
      } catch (e) { toast(e.message); }
    });
    box.querySelectorAll('[data-join-ok], [data-join-no]').forEach((b) => b.onclick = async () => {
      try {
        await api(`/api/classes/${openedClass.id}/requests/${b.dataset.joinOk || b.dataset.joinNo}`, {
          method: 'POST', body: { approve: !!b.dataset.joinOk },
        });
        toast('已处理');
        await openClass(openedClass.id, true);
      } catch (e) { toast(e.message); }
    });
  }
}

function statusLabel(s) {
  return { present: '已到', late: '迟到', leave: '请假', absent: '缺勤' }[s] || s || '—';
}

function renderPlans(plans) {
  currentPlans = plans || [];
  const box = $('planList');
  if (!currentPlans.length) {
    box.innerHTML = '<div class="empty">还没有排课。老师可以在右上角「排课」加入课程表。</div>';
    return;
  }
  box.innerHTML = currentPlans.map((p) => `
    <div class="plan-line">
      <span class="tag blue">${esc(p.course_name || '课程')}</span>
      <b>${esc(p.title)}</b>
      <span class="meta">${esc(p.time_label || '')} ${esc(p.room ? '· ' + p.room : '')} ${p.status === 'started' ? '· 已开课' : ''}</span>
      <span class="actions">
        ${USER.role === 'teacher' ? `<button class="btn small ghost" data-plan-del="${esc(p.id)}">删除</button>` : ''}
      </span>
    </div>
  `).join('');
  box.querySelectorAll('[data-plan-del]').forEach((b) => b.onclick = async () => {
    if (!confirm('删除这条排课？')) return;
    try {
      await api(`/api/plans/${b.dataset.planDel}`, { method: 'DELETE' });
      toast('已删除');
      await openClass(openedClass.id, true);
    } catch (e) { toast(e.message); }
  });
}

function renderStudentStats(students) {
  const box = $('studentStats');
  if (!students || !students.length) {
    box.innerHTML = '<div class="empty">还没有学生数据；有出勤和提交后会自动汇总。</div>';
    return;
  }
  box.innerHTML = `<div style="overflow:auto"><table class="admin-table"><thead><tr><th>学生</th><th>出勤</th><th>提交</th><th>已批</th><th>均分</th></tr></thead><tbody>
    ${students.map((s) => `<tr><td><b>${esc(s.name)}</b><br><span style="color:#8a93a6;font-size:11px">@${esc(s.username || '')}</span></td>
      <td>${s.present}/${s.sessions || 0}<br><span style="color:#8a93a6;font-size:11px">缺勤 ${s.absent} · 迟到 ${s.late}</span></td>
      <td>${s.submitted || 0}/${s.assignments || 0}</td>
      <td>${s.graded || 0}</td>
      <td>${s.avg_score == null ? '—' : Math.round(s.avg_score * 10) / 10}</td></tr>`).join('')}
  </tbody></table></div>`;
}

async function loadAssignments() {
  if (!openedClass) return;
  try {
    const d = await api(`/api/classes/${openedClass.id}/assignments`);
    currentAssignments = d.assignments || [];
    renderAssignments();
  } catch (e) { $('assignmentList').innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}

function renderAssignments() {
  const box = $('assignmentList');
  if (!currentAssignments.length) {
    box.innerHTML = `<div class="empty">${USER.role === 'teacher' ? '还没有任务。点「发布任务」创建作业、随堂测或考试。' : '老师还没有发布任务。'}</div>`;
    return;
  }
  box.innerHTML = currentAssignments.map((a) => {
    const mine = a.mine || null;
    const state = mine ? (mine.status === 'graded' ? `已批 ${mine.score} 分` : '已提交') : '未提交';
    return `<div class="asg-line">
      <span class="tag ${a.kind === 'exam' ? 'red' : a.kind === 'quiz' ? 'orange' : 'blue'}">${esc(a.kind_label || a.kind)}</span>
      <b>${esc(a.title)}</b>
      <span class="meta">${esc(a.course_name || '')} ${a.due_label ? '· 截止 ' + esc(a.due_label) : ''} · ${a.status === 'draft' ? '草稿' : a.status === 'closed' ? '已关闭' : '已发布'}</span>
      ${USER.role === 'student' ? `<span class="tag ${mine ? 'green' : ''}">${esc(state)}</span>` : `<span class="meta">提交 ${a.submission_count || 0} · 已批 ${a.graded_count || 0}</span>`}
      <span class="actions"><button class="btn small ${USER.role === 'student' && !mine ? 'primary' : 'ghost'}" data-asg-open="${esc(a.id)}">${USER.role === 'teacher' ? '查看 / 批改' : (mine ? '查看' : '去完成')}</button></span>
    </div>`;
  }).join('');
  box.querySelectorAll('[data-asg-open]').forEach((b) => b.onclick = () => openAssignment(b.dataset.asgOpen));
}

async function openAssignment(id) {
  openedAssignmentId = id;
  clearInterval(examTimer);
  examTimer = null;
  try {
    const d = await api(`/api/assignments/${id}`);
    currentAssignment = d;
    const a = d;
    $('asgDetailTitle').textContent = a.title;
    $('asgDetailMeta').textContent = `${a.kind_label || a.kind} · ${a.course_name || '班级任务'} · ${a.due_label ? '截止 ' + a.due_label : '无截止'} · 满分 ${a.max_score}`;
    const questions = a.questions || [];
    const mine = a.mine || null;
    let body = `<div id="examCountdown"></div><div class="summary-text" style="font-size:15px">${esc(a.content || '按题目要求完成。')}</div>`;
    if (USER.role === 'teacher') {
      body += questions.length ? `<div class="hr"></div><div class="kv">${questions.map((q, i) => `<div class="k">第 ${i + 1} 题 · ${q.type === 'single' ? '单选' : q.type === 'multiple' ? '多选' : '简答'} · ${q.points} 分</div><div>${esc(q.prompt)}${q.options && q.options.length ? '<br><span style="color:#8a93a6">选项：' + q.options.map(esc).join(' / ') + '</span>' : ''}<br><span style="color:#067647">答案：${esc(Array.isArray(q.answer) ? q.answer.join('、') : (q.answer || '待批改'))}</span></div>`).join('')}</div>` : '';
      body += `<div class="hr"></div><div class="row between"><b>提交名单</b><a class="tag blue" href="/api/assignments/${id}/submissions.csv">导出 CSV</a></div><div id="submissionBox" style="margin-top:10px">加载中…</div>`;
    } else {
      if (mine) {
        body += `<div class="hr"></div><div class="pill-row"><span class="tag ${mine.status === 'graded' ? 'green' : 'blue'}">${mine.status === 'graded' ? '已批改' : '已提交'}</span>${mine.score != null ? `<b>${mine.score} 分</b>` : ''}</div>`;
        if (mine.feedback) body += `<div class="kb-ref">老师反馈：${esc(mine.feedback)}</div>`;
        body += renderMyAnswers(questions, mine.answers || {});
      } else {
        body += `<div class="hr"></div><div id="answerBox" class="answer-sheet">${renderAnswerForm(questions, a.content)}</div>
          <div class="row" style="margin-top:16px"><button class="btn primary" id="btnSubmitAssignment">提交</button></div>`;
      }
    }
    $('asgDetailBody').innerHTML = body;
    $('assignmentDetailModal').classList.add('show');
    if (USER.role === 'teacher') loadSubmissions(id);
    else if (!mine) {
      $('btnSubmitAssignment').onclick = () => submitAssignment(id, questions);
      if (a.kind === 'exam' && a.due_at) startExamTimer(a);
    }
  } catch (e) { toast(e.message); }
}

function startExamTimer(a) {
  const box = $('examCountdown');
  if (!box) return;
  const tick = () => {
    const left = Math.round(a.due_at - Date.now() / 1000);
    if (left <= 0) {
      box.innerHTML = '<div class="kb-ref" style="background:#fff1f2;color:#b42318">考试时间到，已自动交卷。</div>';
      clearInterval(examTimer); examTimer = null;
      if ($('btnSubmitAssignment') && !$('btnSubmitAssignment').disabled) $('btnSubmitAssignment').click();
      return;
    }
    const m = Math.floor(left / 60), s = left % 60;
    box.innerHTML = `<div class="kb-ref">考试模式 · 剩余 <b>${m}:${String(s).padStart(2, '0')}</b>，到时自动交卷</div>`;
  };
  tick();
  examTimer = setInterval(tick, 1000);
}

function renderAnswerForm(questions, content) {
  if (!questions.length) {
    return `<div class="answer-q"><div class="prompt">作答区</div><textarea class="input" id="asgTextAnswer" rows="7" style="width:100%" placeholder="在这里写作业 / 简答题"></textarea></div>`;
  }
  return questions.map((q, i) => {
    const name = `q_${q.id}`;
    if (q.type === 'short') {
      return `<div class="answer-q" data-qid="${esc(q.id)}"><div class="prompt">${i + 1}. ${esc(q.prompt)}（${q.points} 分）</div><textarea class="input" data-short="${esc(q.id)}" rows="4" style="width:100%"></textarea></div>`;
    }
    return `<div class="answer-q" data-qid="${esc(q.id)}"><div class="prompt">${i + 1}. ${esc(q.prompt)}（${q.points} 分）</div>
      ${(q.options || []).map((o, oi) => `<label><input type="${q.type === 'multiple' ? 'checkbox' : 'radio'}" name="${esc(name)}" value="${esc(o)}" /><span>${String.fromCharCode(65 + oi)}. ${esc(o)}</span></label>`).join('') || '<div class="empty">这道题没有选项，请在下方作答。</div>'}
      ${!(q.options || []).length ? `<textarea class="input" data-short="${esc(q.id)}" rows="3" style="width:100%;margin-top:8px"></textarea>` : ''}
    </div>`;
  }).join('');
}

function renderMyAnswers(questions, answers) {
  if (!questions.length) return `<div class="card" style="margin-top:12px"><div class="card-head"><div><h3>我的提交</h3></div></div><div style="white-space:pre-wrap">${esc(answers.text || '—')}</div></div>`;
  return `<div class="card" style="margin-top:12px"><div class="card-head"><div><h3>我的作答</h3></div></div><div class="kv">${questions.map((q, i) => `<div class="k">第 ${i + 1} 题</div><div>${esc(Array.isArray(answers[q.id]) ? answers[q.id].join('、') : (answers[q.id] || '未作答'))}</div>`).join('')}</div></div>`;
}

async function submitAssignment(id, questions) {
  const btn = $('btnSubmitAssignment');
  const answers = {};
  if (!questions.length) {
    answers.text = ($('asgTextAnswer') || {}).value || '';
  } else {
    questions.forEach((q) => {
      if (q.type === 'short') {
        const el = document.querySelector(`[data-short="${q.id}"]`);
        answers[q.id] = el ? el.value.trim() : '';
      } else {
        const picked = [...document.querySelectorAll(`input[name="q_${q.id}"]:checked`)].map((x) => x.value);
        answers[q.id] = q.type === 'multiple' ? picked : (picked[0] || '');
      }
    });
  }
  btn.disabled = true;
  try {
    await api(`/api/assignments/${id}/submit`, { method: 'POST', body: { answers } });
    toast('已提交');
    await loadAssignments();
    await openAssignment(id);
  } catch (e) { toast(e.message); }
  btn.disabled = false;
}

async function loadSubmissions(id) {
  const box = $('submissionBox');
  if (!box) return;
  try {
    const d = await api(`/api/assignments/${id}/submissions`);
    const items = d.items || [];
    box.innerHTML = items.length ? items.map((s) => `
      <div class="submission-line">
        <div class="row between"><b>${esc(s.name || s.student_id)}</b><span class="tag ${s.status === 'graded' ? 'green' : 'orange'}">${s.status === 'graded' ? '已批改' : '待批改'}</span></div>
        <div style="white-space:pre-wrap;margin-top:6px">${esc(s.content || '（无文字作答）')}</div>
        <div class="kv" style="margin-top:6px">${Object.entries(s.answers || {}).map(([k, v]) => `<div class="k">${esc(k)}</div><div>${esc(Array.isArray(v) ? v.join('、') : v)}</div>`).join('')}</div>
        <div class="row"><input class="input" type="number" min="0" max="100" step="0.5" value="${s.score == null ? '' : s.score}" data-score="${esc(s.student_id)}" style="width:86px" placeholder="分数" />
          <input class="input grow" data-feedback="${esc(s.student_id)}" value="${esc(s.feedback || '')}" placeholder="评语（可选）" />
          <button class="btn small primary" data-grade="${esc(s.student_id)}">保存批改</button></div>
      </div>`).join('') : '<div class="empty">还没有学生提交。</div>';
    box.querySelectorAll('[data-grade]').forEach((b) => b.onclick = async () => {
      const sid = b.dataset.grade;
      const score = Number((box.querySelector(`[data-score="${sid}"]`) || {}).value || 0);
      const feedback = ((box.querySelector(`[data-feedback="${sid}"]`) || {}).value || '');
      try {
        await api(`/api/assignments/${id}/grade`, { method: 'POST', body: { student_id: sid, score, feedback } });
        toast('已保存');
        await loadSubmissions(id);
        await loadAssignments();
      } catch (e) { toast(e.message); }
    });
  } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}

function addQuestionEditor() {
  const box = $('questionBox');
  const div = document.createElement('div');
  div.className = 'question-editor';
  const key = `q${++questionSeq}`;
  div.dataset.key = key;
  div.innerHTML = `<div class="q-head"><b style="font-size:13px">题目 ${box.children.length + 1}</b>
    <select class="input q-type" style="width:92px"><option value="single">单选</option><option value="multiple">多选</option><option value="short">简答</option></select>
    <input class="input q-points" type="number" min="1" max="100" value="5" style="width:70px" title="分值" />
    <button class="btn small ghost q-del" type="button">删除</button></div>
    <input class="input q-prompt" placeholder="题干" style="width:100%;margin-bottom:6px" />
    <textarea class="input q-options" rows="2" placeholder="选项，每行一个（单选/多选填写）" style="width:100%;margin-bottom:6px"></textarea>
    <input class="input q-answer" placeholder="正确答案（多选用逗号分隔；简答题留空）" style="width:100%" />`;
  box.appendChild(div);
  div.querySelector('.q-del').onclick = () => { div.remove(); };
}

function collectQuestions() {
  return [...document.querySelectorAll('#questionBox .question-editor')].map((el) => {
    const type = el.querySelector('.q-type').value;
    const prompt = el.querySelector('.q-prompt').value.trim();
    if (!prompt) return null;
    const options = el.querySelector('.q-options').value.split('\n').map((x) => x.trim()).filter(Boolean);
    const answerRaw = el.querySelector('.q-answer').value.trim();
    return {
      type, prompt, options,
      answer: type === 'multiple' ? answerRaw.split(/[,，、]/).map((x) => x.trim()).filter(Boolean) : answerRaw,
      points: Number(el.querySelector('.q-points').value || 5),
    };
  }).filter(Boolean);
}

function renderHistory(sessions) {
  const box = $('historyList');
  if (!sessions.length) {
    box.innerHTML = '<div class="empty">还没有课次。老师开始上课后，这里会出现摘要、全记录和导图入口。</div>';
    return;
  }
  box.innerHTML = sessions.map((s) => `
    <div class="session-line">
      <span class="tag ${s.ended_at ? '' : 'green'}">${s.kind === 'exam' ? '考试' : '上课'}</span>
      <b>${esc(s.title || '未命名')}</b>
      <span>${fmtDate(s.started_at)}</span>
      <span class="actions">
        ${USER.role === 'student' && !s.ended_at ? `<button class="btn small primary" data-history-enter="${esc(s.session_code)}">进入</button>` : ''}
        ${USER.role === 'teacher' && !s.ended_at ? `<button class="btn small primary" data-history-enter="${esc(s.session_code)}">进入</button>` : ''}
        <button class="btn small ghost" data-history-content="${esc(s.session_code)}">上课内容</button>
      </span>
    </div>
  `).join('');
  box.querySelectorAll('[data-history-enter]').forEach((b) => b.onclick = () => openLiveSession(b.dataset.historyEnter));
  box.querySelectorAll('[data-history-content]').forEach((b) => b.onclick = () => openContent(b.dataset.historyContent));
}

async function openLiveSession(code) {
  if (USER.role === 'student') {
    try {
      const d = await api(`/api/sessions/${code}/join-ticket`, { method: 'POST' });
      location.href = `/student?code=${encodeURIComponent(code)}&name=${encodeURIComponent(d.name)}&ticket=${encodeURIComponent(d.ticket)}`;
    } catch (e) { toast(e.message); }
    return;
  }
  try {
    const d = await api(`/api/sessions/${code}/access`);
    window.open(`/teacher?code=${encodeURIComponent(code)}&token=${encodeURIComponent(d.token)}`, '_blank');
  } catch (e) { toast(e.message); }
}

function openContent(code) {
  window.open(`/content?code=${encodeURIComponent(code)}`, '_blank');
}

$('classCreateGo').onclick = async () => {
  const name = $('classNameInput').value.trim();
  if (!name) return toast('请填班级名称');
  try {
    await api('/api/classes', { method: 'POST', body: { name, term: $('classTermInput').value.trim() } });
    closeModal('classModal');
    toast('班级已创建');
    await loadClasses();
  } catch (e) { toast(e.message); }
};

$('joinGo').onclick = async () => {
  const code = $('joinCodeInput').value.trim();
  if (!/^\d{6}$/.test(code)) return toast('请输入 6 位邀请码');
  try {
    const d = await api('/api/classes/join', { method: 'POST', body: { invite_code: code } });
    closeModal('joinModal');
    if (d.pending) toast('申请已提交，等老师通过');
    else toast('已加入班级');
    await loadClasses();
  } catch (e) { toast(e.message); }
};

$('courseCreateGo').onclick = async () => {
  if (!openedClass) return;
  const name = $('courseNameInput').value.trim();
  if (!name) return toast('请填课程名称');
  const schedule = [];
  if ($('schedWeekday').value.trim() || $('schedStart').value.trim() || $('schedRoom').value.trim()) {
    schedule.push({
      weekday: $('schedWeekday').value.trim(), start: $('schedStart').value.trim(),
      end: $('schedEnd').value.trim(), room: $('schedRoom').value.trim(),
    });
  }
  try {
    await api(`/api/classes/${openedClass.id}/courses`, { method: 'POST', body: { name, schedule } });
    closeModal('courseModal');
    toast('课程已添加');
    await openClass(openedClass.id, true);
  } catch (e) { toast(e.message); }
};

$('sessionStartGo').onclick = async () => {
  if (!sessionCourseId) return;
  try {
    const d = await api(`/api/courses/${sessionCourseId}/sessions`, {
      method: 'POST', body: {
        kind: sessionKind, title: $('sessionTitleInput').value.trim(),
        checkin: $('sessionCheckin').checked,
      },
    });
    closeModal('sessionModal');
    toast('课次已创建，正在打开上课页');
    window.open(d.teacher_url, '_blank');
    await openClass(openedClass.id, true);
  } catch (e) { toast(e.message); }
};

$('kbUploadGo').onclick = async () => {
  const file = $('kbFile').files[0];
  const courseId = $('kbCourseId').value;
  if (!file || !courseId) return toast('先选择文件');
  const btn = $('kbUploadGo');
  btn.disabled = true;
  btn.textContent = '解析中…';
  try {
    const res = await fetch(`/api/courses/${courseId}/knowledge?name=${encodeURIComponent(file.name)}`, {
      method: 'POST', headers: { Authorization: `Bearer ${TOKEN}` }, body: file,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `上传失败 ${res.status}`);
    closeModal('kbModal');
    toast(`知识库已切块：${data.chunks || 0} 段`);
    await openKnowledge(courseId);
  } catch (e) { toast(e.message); }
  btn.disabled = false;
  btn.textContent = '上传并切块';
};

async function openKnowledge(courseId) {
  $('kbCourseId').value = courseId;
  $('kbFile').value = '';
  $('kbDocs').innerHTML = '<div class="empty">加载知识库…</div>';
  $('kbModal').classList.add('show');
  try {
    const d = await api(`/api/courses/${courseId}/knowledge`);
    const docs = d.docs || [];
    $('kbDocs').innerHTML = docs.length ? docs.map((k) => `<div class="plan-line"><b>${esc(k.title)}</b><span class="meta">${k.chunks} 段 · ${fmtDate(k.created_at)}</span>
      <span class="actions"><button class="btn small ghost" data-kb-reindex="${esc(k.id)}">重切块</button><button class="btn small danger" data-kb-del="${esc(k.id)}">删除</button></span></div>`).join('') : '<div class="empty">还没有文档。</div>';
    $('kbDocs').querySelectorAll('[data-kb-del]').forEach((b) => b.onclick = async () => {
      if (!confirm('删除这份知识库文档？')) return;
      try { await api(`/api/courses/${courseId}/knowledge/${b.dataset.kbDel}`, { method: 'DELETE' }); toast('已删除'); openKnowledge(courseId); } catch (e) { toast(e.message); }
    });
    $('kbDocs').querySelectorAll('[data-kb-reindex]').forEach((b) => b.onclick = async () => {
      try { const r = await api(`/api/courses/${courseId}/knowledge/${b.dataset.kbReindex}/reindex`, { method: 'POST' }); toast(`已重切 ${r.chunks} 段`); openKnowledge(courseId); } catch (e) { toast(e.message); }
    });
  } catch (e) { $('kbDocs').innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}

function openClassSettings(c) {
  $('classJoinMode').value = c.join_mode || 'open';
  $('classDesc').value = c.description || '';
  $('settingsCode').textContent = c.invite_code || '—';
  $('classSettingsModal').classList.add('show');
}

$('btnSaveClassSettings').onclick = async () => {
  if (!openedClass) return;
  try {
    await api(`/api/classes/${openedClass.id}/join-mode`, { method: 'POST', body: { join_mode: $('classJoinMode').value, description: $('classDesc').value.trim() } });
    toast('已保存');
    closeModal('classSettingsModal');
    await openClass(openedClass.id, true);
  } catch (e) { toast(e.message); }
};

$('btnRotateInvite').onclick = async () => {
  if (!openedClass) return;
  try {
    const d = await api(`/api/classes/${openedClass.id}/invite`, { method: 'POST', body: { expires_days: 30 } });
    $('settingsCode').textContent = d.invite_code;
    toast('邀请码已更新');
    await openClass(openedClass.id, true);
  } catch (e) { toast(e.message); }
};

$('btnArchiveClass').onclick = async () => {
  if (!openedClass || !confirm('归档后学生不能再进入新课堂，确定？')) return;
  try {
    await api(`/api/classes/${openedClass.id}/archive`, { method: 'POST' });
    closeModal('classSettingsModal');
    toast('班级已归档');
    await loadClasses();
  } catch (e) { toast(e.message); }
};

$('btnAddPlan').onclick = () => {
  if (!openedClass) return;
  const courses = openedClass.courses || [];
  $('planCourseSelect').innerHTML = courses.map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join('');
  $('planTitle').value = '';
  $('planTime').value = '';
  $('planRoom').value = '';
  $('planModal').classList.add('show');
};

$('btnCreatePlan').onclick = async () => {
  if (!openedClass) return;
  const courseId = $('planCourseSelect').value;
  const title = $('planTitle').value.trim();
  if (!courseId || !title) return toast('课程和标题都要填');
  const ts = $('planTime').value ? Math.round(new Date($('planTime').value).getTime() / 1000) : null;
  try {
    await api(`/api/classes/${openedClass.id}/plans`, {
      method: 'POST', body: {
        course_id: courseId, title, scheduled_at: ts,
        duration_min: Number($('planDuration').value || 45), room: $('planRoom').value.trim(),
      },
    });
    closeModal('planModal');
    toast('已加入课程表');
    await openClass(openedClass.id, true);
  } catch (e) { toast(e.message); }
};

$('btnNewAssignment').onclick = () => {
  if (!openedClass) return;
  $('asgKind').value = 'homework';
  $('asgTitle').value = '';
  $('asgContent').value = '';
  $('asgDue').value = '';
  $('asgLate').checked = true;
  $('questionBox').innerHTML = '';
  $('asgCourse').innerHTML = '<option value="">不绑定课程</option>' +
    (openedClass.courses || []).map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join('');
  $('assignmentModal').classList.add('show');
};

$('btnAddQuestion').onclick = addQuestionEditor;

$('btnCreateAssignment').onclick = async () => {
  if (!openedClass) return;
  const title = $('asgTitle').value.trim();
  if (!title) return toast('请填标题');
  const btn = $('btnCreateAssignment');
  btn.disabled = true;
  try {
    const due = $('asgDue').value ? Math.round(new Date($('asgDue').value).getTime() / 1000) : null;
    await api(`/api/classes/${openedClass.id}/assignments`, {
      method: 'POST', body: {
        kind: $('asgKind').value, course_id: $('asgCourse').value, title,
        content: $('asgContent').value.trim(), due_at: due,
        allow_late: $('asgLate').checked, questions: collectQuestions(),
      },
    });
    closeModal('assignmentModal');
    toast('任务已发布');
    await loadAssignments();
  } catch (e) { toast(e.message); }
  btn.disabled = false;
};

async function loadAdmin() {
  try {
    const [overview, users, cls, audit] = await Promise.all([
      api('/api/admin/overview'), api('/api/admin/users'), api('/api/admin/classes'), api('/api/admin/audit?limit=30'),
    ]);
    $('adminStats').hidden = false;
    $('adminStats').innerHTML = [
      ['用户', Object.values(overview.users || {}).reduce((a, b) => a + b, 0), `学生 ${overview.users.student || 0} · 教师 ${overview.users.teacher || 0} · 管理员 ${overview.users.admin || 0}`],
      ['班级', overview.classes || 0, `${overview.courses || 0} 门课程`],
      ['课次', overview.sessions || 0, `${overview.active_sessions || 0} 节进行中`],
      ['知识库', overview.knowledge_docs || 0, '已切块的课程文档'],
    ].map(([label, value, hint]) => `
      <div class="metric"><div class="label">${label}</div><div class="value">${esc(value)}</div><div class="hint">${hint}</div></div>
    `).join('');
    classes = cls.classes || [];
    renderClasses();
    $('emptyArea').innerHTML = `<div class="card" style="margin-top:16px">
      <div class="card-head"><div><h3>账号管理</h3><p>创建教师/学生账号，停用异常账号；管理员默认只看账号和统计。</p></div>
        <div class="row"><button class="btn small primary" id="btnAdminNewUser">＋ 新建账号</button>
        <a class="btn small ghost" href="/api/admin/backup">备份数据库</a></div></div>
      <div style="overflow:auto"><table class="admin-table"><thead><tr><th>姓名</th><th>用户名</th><th>角色</th><th>状态</th><th>操作</th></tr></thead><tbody>
      ${(users.users || []).map((u) => `<tr><td>${esc(u.display_name)}</td><td>${esc(u.username)}</td><td>${esc(u.role_label)}</td>
        <td><span class="tag ${u.status === 'active' ? 'green' : 'red'}">${esc(u.status)}</span></td>
        <td><button class="btn small ghost" data-admin-toggle="${esc(u.id)}" data-status="${u.status === 'active' ? 'disabled' : 'active'}">${u.status === 'active' ? '停用' : '启用'}</button></td></tr>`).join('')}
      </tbody></table></div>
    </div>
    <div class="card" style="margin-top:16px">
      <div class="card-head"><div><h3>操作审计</h3><p>最近 30 条管理员/教师关键操作。</p></div></div>
      <div>${(audit.items || []).map((a) => `<div class="audit-line"><b>${esc(a.action)}</b> · ${esc(a.detail || '')}<span style="float:right">${fmtDate(a.created_at)}</span></div>`).join('') || '<div class="empty">暂无记录。</div>'}</div>
    </div>`;
    $('btnAdminNewUser').onclick = () => $('adminUserModal').classList.add('show');
    $('emptyArea').querySelectorAll('[data-admin-toggle]').forEach((b) => b.onclick = async () => {
      try {
        await api(`/api/admin/users/${b.dataset.adminToggle}`, { method: 'POST', body: { status: b.dataset.status } });
        toast('已更新');
        await loadAdmin();
      } catch (e) { toast(e.message); }
    });
  } catch (e) { toast(e.message); }
}

$('btnCreateUser').onclick = async () => {
  try {
    await api('/api/admin/users', {
      method: 'POST', body: {
        username: $('auUsername').value.trim(), display_name: $('auName').value.trim(),
        password: $('auPassword').value, role: $('auRole').value,
      },
    });
    closeModal('adminUserModal');
    toast('账号已创建');
    await loadAdmin();
  } catch (e) { toast(e.message); }
};

if (USER) boot();
