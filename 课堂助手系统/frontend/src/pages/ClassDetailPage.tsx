import { useEffect, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import {
  ArrowLeft, Calendar, BarChart3, ClipboardList, History, Users, Plus,
  Play, FileText, Upload, Trash2, Radio, Copy, RefreshCw, BookOpen,
  Headphones, Brain, CheckCircle2, Clock, AudioWaveform, ShieldCheck, LogOut
} from 'lucide-react';
import { AppShell } from '../components/AppShell';
import { EChartBox } from '../components/EChartBox';
import { ConfirmDialog, Modal } from '../components/Modal';
import { api, fmtDateTime, getToken, getUser } from '../lib/api';

const WEEKDAYS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
const SLOT_COLORS = [
  'border-l-[#d4522e] bg-[#fdf1ec] text-[#7c2d12]',
  'border-l-[#0d9488] bg-[#f0fdfa] text-[#115e59]',
  'border-l-[#d97706] bg-[#fffbeb] text-[#92400e]',
  'border-l-[#3f3f46] bg-[#f4f4f5] text-[#27272a]',
  'border-l-[#0284c7] bg-[#f0f9ff] text-[#075985]',
];

type TabKey = 'courses' | 'board' | 'tasks' | 'history' | 'members';

export function ClassDetailPage() {
  const { classId } = useParams();
  const [params, setParams] = useSearchParams();
  const nav = useNavigate();
  const user = getUser();
  const isTeacher = user?.role === 'teacher';

  const urlTab = (params.get('tab') as TabKey) || 'courses';
  const [tab, setTab] = useState<TabKey>(urlTab);
  const [dash, setDash] = useState<any>(null);
  const [assignments, setAssignments] = useState<any[]>([]);
  const [vpInfo, setVpInfo] = useState<any>(null);
  const [toast, setToast] = useState('');

  // Modals & confirms
  const [showAddCourse, setShowAddCourse] = useState(false);
  const [courseForm, setCourseForm] = useState({ name: '', weekday: '周一', start: '08:00', end: '09:40', room: 'A301' });

  const [startModal, setStartModal] = useState<{ courseId: string; courseName: string; kind: 'lecture' | 'exam' } | null>(null);
  const [startTitle, setStartTitle] = useState('');
  const [startCheckin, setStartCheckin] = useState(true);

  const [kbModal, setKbModal] = useState<{ courseId: string; courseName: string; docs: any[]; uploading: boolean } | null>(null);
  const [courseBoard, setCourseBoard] = useState<any>(null);

  const [showNewAsg, setShowNewAsg] = useState(false);
  const [asgForm, setAsgForm] = useState({ kind: 'homework', course_id: '', title: '', content: '', due: '', allow_late: true });
  const [asgQuestions, setAsgQuestions] = useState<any[]>([]);

  const [openAsg, setOpenAsg] = useState<any>(null);
  const [submissions, setSubmissions] = useState<any[]>([]);
  const [myAnswers, setMyAnswers] = useState<Record<string, any>>({});
  const [myTextAns, setMyTextAns] = useState('');
  const [gradeMap, setGradeMap] = useState<Record<string, { score: string; feedback: string }>>({});

  const [confirmState, setConfirmState] = useState<{
    title: string; description: string; danger?: boolean; confirmLabel?: string; onConfirm: () => void;
  } | null>(null);

  const flash = (m: string) => { setToast(m); window.setTimeout(() => setToast(''), 2800); };

  const switchTab = (next: TabKey) => {
    setTab(next);
    setParams({ tab: next }, { replace: true });
  };

  useEffect(() => {
    const t = params.get('tab') as TabKey | null;
    if (t && ['courses', 'board', 'tasks', 'history', 'members'].includes(t) && t !== tab) {
      setTab(t);
    }
  }, [params]);

  const loadAll = async () => {
    if (!classId) return;
    try {
      const [d, a, vp] = await Promise.all([
        api(`/api/classes/${classId}/dashboard`),
        api(`/api/classes/${classId}/assignments`),
        api('/api/voiceprint/me').catch(() => null),
      ]);
      setDash(d);
      setAssignments(a.assignments || []);
      setVpInfo(vp);
    } catch (e: any) {
      flash(e.message);
    }
  };

  useEffect(() => {
    if (!user) { nav('/login'); return; }
    loadAll();
  }, [classId]);

  const cls = dash?.class;
  const summary = dash?.summary || {};
  const sessions: any[] = dash?.sessions || [];
  const activeSessions: any[] = dash?.active_sessions || [];
  const students: any[] = dash?.students || [];

  const createCourse = async () => {
    if (!courseForm.name.trim()) return flash('请填写课程名称');
    try {
      const schedule = courseForm.weekday || courseForm.start || courseForm.room
        ? [{ weekday: courseForm.weekday, start: courseForm.start, end: courseForm.end, room: courseForm.room }]
        : [];
      await api(`/api/classes/${classId}/courses`, { method: 'POST', json: { name: courseForm.name.trim(), schedule } });
      setShowAddCourse(false);
      setCourseForm({ name: '', weekday: '周一', start: '08:00', end: '09:40', room: 'A301' });
      flash('课程与周课表已添加');
      loadAll();
    } catch (e: any) {
      flash(e.message);
    }
  };

  const deleteCourse = (co: any) => {
    setConfirmState({
      title: '删除课程',
      description: `确认删除课程「${co.name}」吗？该课程关联的知识库与课次也会一并清除。`,
      danger: true,
      confirmLabel: '确认删除',
      onConfirm: async () => {
        setConfirmState(null);
        try {
          await api(`/api/courses/${co.id}`, { method: 'DELETE' });
          flash('课程已删除');
          loadAll();
        } catch (e: any) {
          flash(e.message);
        }
      },
    });
  };

  const toggleJoinMode = async () => {
    if (!cls) return;
    const next = cls.join_mode === 'approval' ? 'open' : 'approval';
    try {
      await api(`/api/classes/${classId}/settings`, {
        method: 'POST',
        json: { join_mode: next, description: cls.description || '' },
      });
      flash(next === 'approval' ? '已切换为：需教师审批入班' : '已切换为：输码自由加入');
      loadAll();
    } catch (e: any) {
      flash(e.message);
    }
  };

  const handleStartSession = async () => {
    if (!startModal) return;
    try {
      const res = await api(`/api/courses/${startModal.courseId}/sessions`, {
        method: 'POST',
        json: { kind: startModal.kind, title: startTitle.trim(), checkin: startCheckin },
      });
      setStartModal(null);
      nav(`/classroom/${res.code}`);
    } catch (e: any) {
      flash(e.message);
    }
  };

  const openKb = async (courseId: string, courseName: string) => {
    setKbModal({ courseId, courseName, docs: [], uploading: false });
    try {
      const d = await api(`/api/courses/${courseId}/knowledge`);
      setKbModal((prev) => (prev ? { ...prev, docs: d.docs || [] } : null));
    } catch (e: any) {
      flash(e.message);
    }
  };

  const uploadKbFile = async (file: File) => {
    if (!kbModal) return;
    setKbModal((p) => (p ? { ...p, uploading: true } : null));
    try {
      const res = await fetch(`/api/courses/${kbModal.courseId}/knowledge?name=${encodeURIComponent(file.name)}`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${getToken()}` },
        body: file,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || '上传失败');
      flash(`知识库《${data.title}》索引就绪（${data.chunk_count} 段 · ${data.engine}）`);
      openKb(kbModal.courseId, kbModal.courseName);
      loadAll();
    } catch (e: any) {
      flash(e.message);
      setKbModal((p) => (p ? { ...p, uploading: false } : null));
    }
  };

  const delKb = async (docId: string) => {
    if (!kbModal) return;
    await api(`/api/courses/${kbModal.courseId}/knowledge/${docId}`, { method: 'DELETE' });
    flash('已移除该知识库文档');
    openKb(kbModal.courseId, kbModal.courseName);
    loadAll();
  };

  const openCourseDashboard = async (courseId: string) => {
    try {
      const d = await api(`/api/courses/${courseId}/dashboard`);
      setCourseBoard(d);
    } catch (e: any) {
      flash(e.message);
    }
  };

  const createAssignment = async () => {
    if (!asgForm.title.trim()) return flash('请输入任务标题');
    try {
      const due_at = asgForm.due ? Math.round(new Date(asgForm.due).getTime() / 1000) : null;
      await api(`/api/classes/${classId}/assignments`, {
        method: 'POST',
        json: {
          kind: asgForm.kind,
          course_id: asgForm.course_id,
          title: asgForm.title.trim(),
          content: asgForm.content.trim(),
          due_at,
          allow_late: asgForm.allow_late,
          questions: asgQuestions.filter((q) => q.prompt.trim()),
        },
      });
      setShowNewAsg(false);
      setAsgForm({ kind: 'homework', course_id: '', title: '', content: '', due: '', allow_late: true });
      setAsgQuestions([]);
      flash('任务已发布并通知全班');
      loadAll();
    } catch (e: any) {
      flash(e.message);
    }
  };

  const inspectAsg = async (a: any) => {
    setOpenAsg(a);
    setMyAnswers({});
    setMyTextAns('');
    if (isTeacher || user?.role === 'admin') {
      const d = await api(`/api/assignments/${a.id}/submissions`).catch(() => ({ items: [] }));
      setSubmissions(d.items || []);
      const gm: Record<string, { score: string; feedback: string }> = {};
      (d.items || []).forEach((s: any) => {
        gm[s.student_id] = { score: s.score != null ? String(s.score) : '', feedback: s.feedback || '' };
      });
      setGradeMap(gm);
    }
  };

  const submitAsg = async () => {
    if (!openAsg) return;
    if ((openAsg.questions || []).length === 0 && !myTextAns.trim()) {
      return flash('请先输入作答内容');
    }
    try {
      const res = await api(`/api/assignments/${openAsg.id}/submit`, {
        method: 'POST',
        json: { answers: myAnswers, content: myTextAns },
      });
      flash(res.score != null ? `已提交，客观题自动判分：${res.score} 分` : '已提交，等待老师批改');
      setOpenAsg(null);
      loadAll();
    } catch (e: any) {
      flash(e.message);
    }
  };

  const saveGrade = async (studentId: string) => {
    if (!openAsg) return;
    const g = gradeMap[studentId];
    try {
      await api(`/api/assignments/${openAsg.id}/grade`, {
        method: 'POST',
        json: { student_id: studentId, score: Number(g?.score || 0), feedback: g?.feedback || '' },
      });
      flash('批改已保存并通知学生');
      inspectAsg(openAsg);
      loadAll();
    } catch (e: any) {
      flash(e.message);
    }
  };

  // ECharts 配置（暖色调新主题）
  const trendSessions = [...sessions].slice(0, 10).reverse();
  const trendOption = {
    tooltip: { trigger: 'axis' },
    legend: { top: 0, textStyle: { fontSize: 12, color: '#57534e' } },
    grid: { left: 42, right: 42, top: 38, bottom: 32 },
    xAxis: {
      type: 'category',
      data: trendSessions.map((s) => (s.title || s.code).slice(0, 6)),
      axisLabel: { fontSize: 11, color: '#78716c' },
    },
    yAxis: [
      { type: 'value', name: '出勤%', max: 100, axisLabel: { fontSize: 11, color: '#78716c' } },
      { type: 'value', name: '字幕句数', axisLabel: { fontSize: 11, color: '#78716c' } },
    ],
    series: [
      {
        name: '出勤率 (%)',
        type: 'bar',
        barMaxWidth: 26,
        itemStyle: { color: '#d4522e', borderRadius: [6, 6, 0, 0] },
        data: trendSessions.map((s) => s.attendance_rate ?? 0),
      },
      {
        name: '课堂字幕数',
        type: 'line',
        yAxisIndex: 1,
        smooth: true,
        itemStyle: { color: '#0d9488' },
        lineStyle: { width: 2.5 },
        data: trendSessions.map((s) => s.item_count || 0),
      },
    ],
  };

  const gaugeOption = {
    series: [{
      type: 'gauge',
      startAngle: 200,
      endAngle: -20,
      progress: { show: true, width: 14, roundCap: true, itemStyle: { color: '#0d9488' } },
      axisLine: { lineStyle: { width: 14, color: [[1, '#efede6']] } },
      pointer: { show: false },
      axisTick: { show: false },
      splitLine: { show: false },
      axisLabel: { show: false },
      detail: { valueAnimation: true, fontSize: 28, fontWeight: 800, color: '#18181b', offsetCenter: [0, '8%'], formatter: '{value}%' },
      title: { offsetCenter: [0, '44%'], fontSize: 12, color: '#78716c' },
      data: [{ value: summary.attendance_rate || 0, name: '班级平均出勤率' }],
    }],
  };

  const weekSlots: Record<string, any[]> = {};
  WEEKDAYS.forEach((d) => { weekSlots[d] = []; });
  (cls?.courses || []).forEach((co: any, ci: number) => {
    (co.schedule || []).forEach((sl: any) => {
      const wd = String(sl.weekday || '').replace('星期', '周');
      const day = WEEKDAYS.find((d) => wd.includes(d));
      if (day) weekSlots[day].push({ course: co, slot: sl, color: SLOT_COLORS[ci % SLOT_COLORS.length] });
    });
  });

  return (
    <AppShell
      title={cls?.name || '班级空间'}
      subtitle={cls ? `${cls.term || '当前学期'} · 主讲 ${cls.teacher_name} · ${summary.member_count || 0} 名学生` : '加载中…'}
      actions={
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => nav(user?.role === 'admin' ? '/admin' : '/portal')}
            className="inline-flex items-center gap-1 rounded-xl border border-[#e6e3db] bg-white px-3 py-2 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]"
          >
            <ArrowLeft className="h-3.5 w-3.5" /> 工作台
          </button>
          {isTeacher && cls && (
            <div className="hidden items-center gap-1.5 rounded-xl border border-[#e6e3db] bg-white px-3 py-1.5 sm:flex">
              <span className="text-[11px] font-semibold text-[#78716c]">邀请码</span>
              <span className="font-mono text-sm font-extrabold tracking-widest text-[#d4522e]">{cls.invite_code}</span>
              <button
                type="button"
                onClick={() => { navigator.clipboard?.writeText(cls.invite_code); flash('邀请码已复制'); }}
                className="rounded p-1 text-[#78716c] hover:bg-[#f6f5f0] hover:text-[#18181b]"
                title="复制邀请码"
              >
                <Copy className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                onClick={async () => {
                  const r = await api(`/api/classes/${classId}/invite/rotate`, { method: 'POST' });
                  flash(`邀请码已更新为：${r.invite_code}`);
                  loadAll();
                }}
                className="rounded p-1 text-[#78716c] hover:bg-[#f6f5f0] hover:text-[#18181b]"
                title="重置邀请码"
              >
                <RefreshCw className="h-3.5 w-3.5" />
              </button>
            </div>
          )}
        </div>
      }
    >
      {/* 正在上课横幅 */}
      {activeSessions.length > 0 && (
        <div className="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[#14b8a6]/35 bg-[#121316] px-5 py-4 text-white">
          <div className="flex items-center gap-3">
            <span className="relative flex h-3 w-3">
              <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-[#14b8a6] opacity-75" />
              <span className="relative inline-flex h-3 w-3 rounded-full bg-[#14b8a6]" />
            </span>
            <div>
              <div className="text-sm font-extrabold">
                {activeSessions[0].kind === 'exam' ? '正在考试' : '正在上课'}：{activeSessions[0].title}
                {activeSessions[0].checkin_open && (
                  <span className="ml-2 rounded-full bg-[#0d9488]/30 px-2.5 py-0.5 text-[11px] font-bold text-[#5eead4]">签到开放中</span>
                )}
              </div>
              <div className="text-xs text-[#a8a29e]">课程码 {activeSessions[0].code} · 实时三行字幕与互动通道已开启</div>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button type="button" onClick={() => nav(`/classroom/${activeSessions[0].code}`)} className="inline-flex items-center gap-1.5 rounded-xl bg-[#d4522e] px-4 py-2 text-xs font-bold text-white hover:bg-[#b84221]">
              <Radio className="h-3.5 w-3.5" /> {isTeacher ? '回到上课演播台' : '立即进入并签到'}
            </button>
            <button type="button" onClick={() => nav(`/sessions/${activeSessions[0].code}/content`)} className="rounded-xl border border-white/15 bg-white/10 px-3.5 py-2 text-xs font-semibold text-white hover:bg-white/15">
              上课内容
            </button>
          </div>
        </div>
      )}

      {/* KPI 条 + 下划线式分段导航 */}
      <div className="mb-6 rounded-2xl border border-[#e6e3db] bg-white">
        <div className="grid grid-cols-2 divide-x divide-y divide-[#efede6] sm:grid-cols-4 sm:divide-y-0">
          {[
            ['班级成员', `${summary.member_count || 0} 人`],
            ['累计课次', `${summary.session_count || 0} 节`],
            ['平均出勤率', `${summary.attendance_rate || 0}%`],
            ['累计授课', `${summary.total_minutes || 0} 分钟`],
          ].map(([k, v]) => (
            <div key={k} className="px-5 py-4">
              <div className="text-[11px] font-semibold text-[#78716c]">{k}</div>
              <div className="mt-1 font-mono text-xl font-extrabold text-[#18181b] tabular-nums">{v}</div>
            </div>
          ))}
        </div>

        <div className="flex flex-wrap gap-1 border-t border-[#efede6] px-4 pt-2">
          {([
            ['courses', '课程与周课表', Calendar],
            ['board', '班级数据看板', BarChart3],
            ['tasks', `作业 · 随堂测 (${assignments.length})`, ClipboardList],
            ['history', `历史课次产出 (${sessions.length})`, History],
            ['members', `成员与设置 (${cls?.members?.length || 0})`, Users],
          ] as const).map(([key, label, Icon]) => (
            <button
              key={key}
              type="button"
              onClick={() => switchTab(key)}
              className={`inline-flex items-center gap-1.5 border-b-2 px-4 py-2.5 text-xs font-bold transition ${
                tab === key
                  ? 'border-[#d4522e] text-[#d4522e]'
                  : 'border-transparent text-[#64635e] hover:text-[#18181b]'
              }`}
            >
              <Icon className="h-3.5 w-3.5" /> {label}
            </button>
          ))}
        </div>
      </div>

      {/* TAB 1: 课程与周课表 */}
      {tab === 'courses' && (
        <div className="space-y-5">
          <div className="rounded-2xl border border-[#e6e3db] bg-white p-5">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-extrabold text-[#18181b]">班级周课表</h3>
                <p className="text-xs text-[#78716c]">点击课表块直接打开该课程数据看板与历史产出。</p>
              </div>
              {isTeacher && (
                <button type="button" onClick={() => setShowAddCourse(true)} className="inline-flex items-center gap-1.5 rounded-xl bg-[#d4522e] px-3.5 py-2 text-xs font-bold text-white hover:bg-[#b84221]">
                  <Plus className="h-3.5 w-3.5" /> 添加课程
                </button>
              )}
            </div>
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 lg:grid-cols-7">
              {WEEKDAYS.map((day) => (
                <div key={day} className="flex min-h-32 flex-col overflow-hidden rounded-xl border border-[#e6e3db] bg-[#faf9f6]">
                  <div className="border-b border-[#e6e3db] bg-[#f3f1ea] py-1.5 text-center text-xs font-bold text-[#57534e]">{day}</div>
                  <div className="flex-1 space-y-2 p-2">
                    {weekSlots[day].length === 0 ? (
                      <div className="py-7 text-center text-xs text-[#d6d3ca]">—</div>
                    ) : (
                      weekSlots[day].map((item, idx) => (
                        <button
                          key={idx}
                          type="button"
                          onClick={() => openCourseDashboard(item.course.id)}
                          className={`block w-full rounded-lg border-l-4 p-2 text-left transition hover:opacity-90 ${item.color}`}
                        >
                          <div className="text-xs font-bold leading-snug">{item.course.name}</div>
                          <div className="mt-1 font-mono text-[10px] opacity-80">{item.slot.start}{item.slot.end ? `-${item.slot.end}` : ''}</div>
                          {item.slot.room && <div className="text-[10px] opacity-75">{item.slot.room}</div>}
                        </button>
                      ))
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            {(cls?.courses || []).map((co: any) => (
              <div key={co.id} className="rounded-2xl border border-[#e6e3db] bg-white p-5">
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <BookOpen className="h-4 w-4 text-[#d4522e]" />
                      <h4 className="text-base font-extrabold text-[#18181b]">{co.name}</h4>
                    </div>
                    <p className="mt-1 text-xs text-[#64635e]">
                      {(co.schedule || []).map((s: any) => `${s.weekday} ${s.start}-${s.end} ${s.room}`).join(' · ') || '暂未排时间表'}
                    </p>
                    <span className="mt-2 inline-block rounded-full bg-[#f6f5f0] px-2.5 py-0.5 text-[11px] font-semibold text-[#57534e]">
                      课程知识库：{co.kb_count || 0} 份资料
                    </span>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <button type="button" onClick={() => openCourseDashboard(co.id)} className="rounded-xl border border-[#e6e3db] bg-white px-3 py-1.5 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]">
                      课程看板
                    </button>
                    {isTeacher && (
                      <button type="button" onClick={() => deleteCourse(co)} className="rounded-xl p-1.5 text-[#a8a29e] hover:bg-[#fef2f2] hover:text-[#dc2626]" title="删除课程">
                        <Trash2 className="h-4 w-4" />
                      </button>
                    )}
                  </div>
                </div>

                {isTeacher && (
                  <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-[#f3f1ea] pt-3.5">
                    <button
                      type="button"
                      onClick={() => { setStartModal({ courseId: co.id, courseName: co.name, kind: 'lecture' }); setStartTitle(''); setStartCheckin(true); }}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-[#d4522e] px-3.5 py-2 text-xs font-bold text-white hover:bg-[#b84221]"
                    >
                      <Play className="h-3.5 w-3.5" /> 开始上课
                    </button>
                    <button
                      type="button"
                      onClick={() => { setStartModal({ courseId: co.id, courseName: co.name, kind: 'exam' }); setStartTitle(`${co.name} · 随堂考试`); setStartCheckin(true); }}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-[#fde68a] bg-[#fffbeb] px-3.5 py-2 text-xs font-bold text-[#b45309] hover:bg-[#fef3c7]"
                    >
                      <Clock className="h-3.5 w-3.5" /> 发起考试
                    </button>
                    <button
                      type="button"
                      onClick={() => openKb(co.id, co.name)}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-[#e6e3db] bg-white px-3.5 py-2 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]"
                    >
                      <Upload className="h-3.5 w-3.5" /> 知识库资料
                    </button>
                  </div>
                )}
              </div>
            ))}
            {(cls?.courses || []).length === 0 && (
              <div className="col-span-full rounded-2xl border border-dashed border-[#d6d3ca] bg-white py-12 text-center text-sm text-[#78716c]">
                暂未添加课程{isTeacher ? '，点击上方「添加课程」排定周课表。' : '，等待任课老师添加课程。'}
              </div>
            )}
          </div>
        </div>
      )}

      {/* TAB 2: 班级数据看板 */}
      {tab === 'board' && (
        <div className="space-y-5">
          <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
            <div className="rounded-2xl border border-[#e6e3db] bg-white p-5 lg:col-span-4">
              <h3 className="text-sm font-bold text-[#18181b]">班级综合出勤率</h3>
              <EChartBox option={gaugeOption} height={240} />
            </div>
            <div className="rounded-2xl border border-[#e6e3db] bg-white p-5 lg:col-span-8">
              <h3 className="text-sm font-bold text-[#18181b]">近 10 节课次出勤率与内容产出趋势</h3>
              {trendSessions.length > 0 ? (
                <EChartBox option={trendOption} height={240} />
              ) : (
                <div className="flex h-60 items-center justify-center text-xs text-[#a8a29e]">开课后自动生成趋势图</div>
              )}
            </div>
          </div>

          <div className="rounded-2xl border border-[#e6e3db] bg-white p-5">
            <h3 className="mb-3 text-sm font-bold text-[#18181b]">学生出勤与任务学情明细</h3>
            {students.length === 0 ? (
              <p className="py-8 text-center text-xs text-[#a8a29e]">暂无学生数据</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-[#efede6] text-[#78716c]">
                    <tr>
                      <th className="py-2.5">学生</th>
                      <th>出勤率</th>
                      <th>到课 / 请假 / 缺勤</th>
                      <th>作业提交</th>
                      <th>平均分</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#f3f1ea]">
                    {students.map((s) => (
                      <tr key={s.id} className="hover:bg-[#faf9f6]">
                        <td className="py-3 font-bold text-[#18181b]">{s.name} <span className="font-normal text-[#a8a29e]">@{s.username}</span></td>
                        <td className="w-44">
                          <div className="flex items-center gap-2">
                            <div className="h-2 flex-1 overflow-hidden rounded-full bg-[#efede6]">
                              <div className="h-full rounded-full bg-[#0d9488]" style={{ width: `${s.attendance_rate}%` }} />
                            </div>
                            <span className="font-mono font-bold text-[#18181b] tabular-nums">{s.attendance_rate}%</span>
                          </div>
                        </td>
                        <td className="font-mono text-[#57534e]">{s.present} / {s.leave} / <span className={s.absent > 0 ? 'font-bold text-[#dc2626]' : ''}>{s.absent}</span></td>
                        <td className="font-mono">{s.submitted} / {s.assignments}</td>
                        <td className="font-mono font-bold text-[#d4522e]">{s.avg_score != null ? `${s.avg_score} 分` : '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      )}

      {/* TAB 3: 作业 · 随堂测 · 考试 */}
      {tab === 'tasks' && (
        <div className="rounded-2xl border border-[#e6e3db] bg-white p-5">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-extrabold text-[#18181b]">作业 · 随堂练习 · 考试</h3>
              <p className="text-xs text-[#78716c]">课堂语音自动捕获经老师手动发布后的任务也会实时汇总于此。</p>
            </div>
            {isTeacher && (
              <button type="button" onClick={() => setShowNewAsg(true)} className="inline-flex items-center gap-1.5 rounded-xl bg-[#d4522e] px-3.5 py-2 text-xs font-bold text-white hover:bg-[#b84221]">
                <Plus className="h-3.5 w-3.5" /> 发布新任务
              </button>
            )}
          </div>
          <div className="space-y-2.5">
            {assignments.map((a) => (
              <div key={a.id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-4 py-3.5">
                <div>
                  <div className="flex items-center gap-2">
                    <span className={`rounded-md px-2 py-0.5 text-[11px] font-bold ${
                      a.kind === 'exam' ? 'bg-[#fef2f2] text-[#dc2626]' : a.kind === 'quiz' ? 'bg-[#fffbeb] text-[#b45309]' : 'bg-[#fdf1ec] text-[#b84221]'
                    }`}>{a.kind_label}</span>
                    <span className="text-sm font-bold text-[#18181b]">{a.title}</span>
                    {a.course_name && <span className="text-xs text-[#78716c]">· {a.course_name}</span>}
                  </div>
                  <p className="mt-1 text-xs text-[#64635e]">
                    {a.due_at ? `截止 ${fmtDateTime(a.due_at)}` : '不限截止时间'} · 满分 {a.max_score} 分
                    {isTeacher ? ` · 已交 ${a.submission_count} 人 / 已批 ${a.graded_count} 人` : ''}
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  {!isTeacher && a.mine && (
                    <span className="rounded-full bg-[#ecfdf5] px-2.5 py-1 text-xs font-bold text-[#0d9488]">
                      {a.mine.status === 'graded' ? `已批改 · ${a.mine.score} 分` : '已提交'}
                    </span>
                  )}
                  <button type="button" onClick={() => inspectAsg(a)} className="rounded-xl border border-[#e6e3db] bg-white px-3.5 py-1.5 text-xs font-bold text-[#d4522e] hover:border-[#d4522e]">
                    {isTeacher ? '查看 / 批改' : a.mine ? '查看作答' : '立即作答'}
                  </button>
                </div>
              </div>
            ))}
            {assignments.length === 0 && <p className="py-10 text-center text-xs text-[#a8a29e]">暂无发布的作业或随堂测验</p>}
          </div>
        </div>
      )}

      {/* TAB 4: 历史课次与产出 */}
      {tab === 'history' && (
        <div className="rounded-2xl border border-[#e6e3db] bg-white p-5">
          <h3 className="mb-4 text-sm font-extrabold text-[#18181b]">历史上课产出归档（{sessions.length} 节）</h3>
          <div className="space-y-3">
            {sessions.map((s) => (
              <div key={s.id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#e6e3db] bg-[#faf9f6] p-4">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className={`rounded-md px-2 py-0.5 text-[11px] font-bold ${
                      s.status !== 'ended' ? 'bg-[#ecfdf5] text-[#0d9488]' : 'bg-[#efede6] text-[#57534e]'
                    }`}>{s.kind === 'exam' ? '考试' : '上课'}{s.status !== 'ended' ? ' · 进行中' : ''}</span>
                    <span className="text-sm font-bold text-[#18181b]">{s.title}</span>
                    <span className="text-xs text-[#78716c]">{s.course_name} · {fmtDateTime(s.started_at)}</span>
                  </div>
                  <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px]">
                    {s.attendance_rate != null && <span className="rounded-full bg-[#fdf1ec] px-2.5 py-0.5 font-bold text-[#b84221]">出勤 {s.attendance_rate}% ({s.attendance_checked}/{s.attendance_total})</span>}
                    <span className="rounded-full bg-white px-2.5 py-0.5 text-[#57534e]">全记录 {s.item_count} 句</span>
                    {s.has_summary && <span className="rounded-full bg-[#ecfdf5] px-2.5 py-0.5 font-semibold text-[#0d9488]">重点摘要就绪</span>}
                    {s.has_mindmap && <span className="rounded-full bg-[#fffbeb] px-2.5 py-0.5 font-semibold text-[#b45309]">思维导图就绪</span>}
                    {s.has_audio && <span className="rounded-full bg-[#f0f9ff] px-2.5 py-0.5 font-semibold text-[#0284c7]">原声可回听</span>}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  {s.status !== 'ended' && (
                    <button type="button" onClick={() => nav(`/classroom/${s.code}`)} className="rounded-xl bg-[#d4522e] px-3 py-1.5 text-xs font-bold text-white hover:bg-[#b84221]">
                      进入教室
                    </button>
                  )}
                  <button type="button" onClick={() => nav(`/sessions/${s.code}/content?tab=summary`)} className="inline-flex items-center gap-1 rounded-xl border border-[#e6e3db] bg-white px-3 py-1.5 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]">
                    <FileText className="h-3.5 w-3.5" /> 重点摘要
                  </button>
                  <button type="button" onClick={() => nav(`/sessions/${s.code}/content?tab=full`)} className="inline-flex items-center gap-1 rounded-xl border border-[#e6e3db] bg-white px-3 py-1.5 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]">
                    <Headphones className="h-3.5 w-3.5" /> 全记录回听
                  </button>
                  <button type="button" onClick={() => nav(`/sessions/${s.code}/content?tab=mindmap`)} className="inline-flex items-center gap-1 rounded-xl border border-[#e6e3db] bg-white px-3 py-1.5 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]">
                    <Brain className="h-3.5 w-3.5" /> 思维导图
                  </button>
                </div>
              </div>
            ))}
            {sessions.length === 0 && <p className="py-10 text-center text-xs text-[#a8a29e]">暂无历史课次，选择一门课程点击「开始上课」即可产生记录。</p>}
          </div>
        </div>
      )}

      {/* TAB 5: 成员与班级设置 */}
      {tab === 'members' && (
        <div className="space-y-5">
          {isTeacher && cls && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[#e6e3db] bg-white p-5">
              <div>
                <h4 className="text-sm font-bold text-[#18181b]">入班权限设置</h4>
                <p className="text-xs text-[#64635e]">当前模式：{cls.join_mode === 'approval' ? '需教师审批后入班' : '输入 6 位邀请码直接加入'}</p>
              </div>
              <button type="button" onClick={toggleJoinMode} className="rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-4 py-2 text-xs font-bold text-[#18181b] hover:border-[#d4522e] hover:text-[#d4522e]">
                切换为{cls.join_mode === 'approval' ? '开放直入' : '审批加入'}
              </button>
            </div>
          )}

          {!isTeacher && user?.role === 'student' && (
            <div className="flex items-center justify-between rounded-2xl border border-[#e6e3db] bg-white p-5">
              <div>
                <h4 className="text-sm font-bold text-[#18181b]">退出当前班级</h4>
                <p className="text-xs text-[#64635e]">退出后将不再收到该班级的开课与作业通知。</p>
              </div>
              <button
                type="button"
                onClick={() => setConfirmState({
                  title: '退出班级',
                  description: `确认退出「${cls?.name}」吗？`,
                  danger: true,
                  confirmLabel: '确认退出',
                  onConfirm: async () => {
                    setConfirmState(null);
                    await api(`/api/classes/${classId}/leave`, { method: 'POST' });
                    nav('/portal');
                  },
                })}
                className="inline-flex items-center gap-1.5 rounded-xl border border-[#fecaca] bg-[#fef2f2] px-4 py-2 text-xs font-bold text-[#dc2626] hover:bg-[#fee2e2]"
              >
                <LogOut className="h-3.5 w-3.5" /> 退出班级
              </button>
            </div>
          )}

          <div className="space-y-4 rounded-2xl border border-[#e6e3db] bg-white p-5">
            {isTeacher && (cls?.pending_requests || []).length > 0 && (
              <div className="rounded-xl border border-[#fde68a] bg-[#fffbeb] p-4">
                <h4 className="mb-2 text-xs font-bold text-[#92400e]">待审批入班申请 ({cls.pending_requests.length})</h4>
                <div className="space-y-2">
                  {cls.pending_requests.map((r: any) => (
                    <div key={r.id} className="flex items-center justify-between rounded-lg bg-white px-3.5 py-2.5 text-xs">
                      <span className="font-bold text-[#18181b]">{r.display_name} (@{r.username})</span>
                      <div className="flex gap-2">
                        <button type="button" onClick={async () => { await api(`/api/classes/${classId}/requests/${r.id}`, { method: 'POST', json: { approve: true } }); flash('已批准入班'); loadAll(); }} className="rounded-lg bg-[#0d9488] px-3 py-1 font-bold text-white">通过</button>
                        <button type="button" onClick={async () => { await api(`/api/classes/${classId}/requests/${r.id}`, { method: 'POST', json: { approve: false } }); flash('已拒绝申请'); loadAll(); }} className="rounded-lg bg-[#fef2f2] px-3 py-1 font-bold text-[#dc2626]">拒绝</button>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <h3 className="text-sm font-extrabold text-[#18181b]">班级花名册（{cls?.members?.length || 0} 人）</h3>
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
              {(cls?.members || []).map((m: any) => (
                <div key={m.id} className="flex items-center justify-between rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2.5">
                  <div>
                    <div className="text-sm font-bold text-[#18181b]">{m.display_name}</div>
                    <div className="text-[11px] text-[#78716c]">@{m.username} · {fmtDateTime(m.joined_at)}</div>
                  </div>
                  {isTeacher && (
                    <button
                      type="button"
                      onClick={() => setConfirmState({
                        title: '移出班级成员',
                        description: `确认将「${m.display_name}」移出本班级吗？`,
                        danger: true,
                        confirmLabel: '确认移出',
                        onConfirm: async () => {
                          setConfirmState(null);
                          await api(`/api/classes/${classId}/members/${m.id}`, { method: 'DELETE' });
                          flash(`已移出 ${m.display_name}`);
                          loadAll();
                        },
                      })}
                      className="rounded-lg p-1.5 text-[#a8a29e] hover:bg-[#fef2f2] hover:text-[#dc2626]"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>
              ))}
              {(cls?.members || []).length === 0 && <p className="col-span-full py-6 text-center text-xs text-[#a8a29e]">暂无学生加入</p>}
            </div>
          </div>
        </div>
      )}

      {/* 添加课程弹窗 */}
      <Modal
        open={showAddCourse}
        onClose={() => setShowAddCourse(false)}
        title="添加班级课程与周课表"
        maxWidth="max-w-md"
        footer={
          <>
            <button type="button" onClick={() => setShowAddCourse(false)} className="rounded-xl px-4 py-2 text-xs font-semibold text-[#78716c]">取消</button>
            <button type="button" onClick={createCourse} className="rounded-xl bg-[#d4522e] px-5 py-2 text-xs font-bold text-white hover:bg-[#b84221]">添加课程</button>
          </>
        }
      >
        <div className="space-y-3">
          <div>
            <label className="mb-1 block text-xs font-bold text-[#57534e]">课程名称</label>
            <input autoFocus value={courseForm.name} onChange={(e) => setCourseForm({ ...courseForm, name: e.target.value })} placeholder="例如：数据结构与算法" className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm outline-none focus:border-[#d4522e] focus:bg-white" />
          </div>
          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="mb-1 block text-xs font-bold text-[#57534e]">上课星期</label>
              <select value={courseForm.weekday} onChange={(e) => setCourseForm({ ...courseForm, weekday: e.target.value })} className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm">
                {WEEKDAYS.map((d) => <option key={d} value={d}>{d}</option>)}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs font-bold text-[#57534e]">教室</label>
              <input value={courseForm.room} onChange={(e) => setCourseForm({ ...courseForm, room: e.target.value })} placeholder="A301" className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm" />
            </div>
          </div>
          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="mb-1 block text-xs font-bold text-[#57534e]">开始时间</label>
              <input value={courseForm.start} onChange={(e) => setCourseForm({ ...courseForm, start: e.target.value })} className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm" />
            </div>
            <div>
              <label className="mb-1 block text-xs font-bold text-[#57534e]">结束时间</label>
              <input value={courseForm.end} onChange={(e) => setCourseForm({ ...courseForm, end: e.target.value })} className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm" />
            </div>
          </div>
        </div>
      </Modal>

      {/* 开始上课 / 考试弹窗（含课前声纹就绪检查） */}
      <Modal
        open={!!startModal}
        onClose={() => setStartModal(null)}
        title={startModal ? `${startModal.kind === 'exam' ? '发起随堂考试' : '开始实时上课'} · ${startModal.courseName}` : ''}
        subtitle="开课将自动加载本课程知识库与热词，并推送开课与签到通知给全班。"
        maxWidth="max-w-md"
        footer={
          <>
            <button type="button" onClick={() => setStartModal(null)} className="rounded-xl px-4 py-2 text-xs font-semibold text-[#78716c]">取消</button>
            <button type="button" onClick={handleStartSession} className="rounded-xl bg-[#d4522e] px-5 py-2 text-xs font-bold text-white hover:bg-[#b84221]">确认并进入教室</button>
          </>
        }
      >
        <div className="space-y-3.5">
          <div>
            <label className="mb-1 block text-xs font-bold text-[#57534e]">本节主题（可选）</label>
            <input autoFocus value={startTitle} onChange={(e) => setStartTitle(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') handleStartSession(); }} placeholder="例如：第 4 讲 · 二叉树遍历" className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2 text-sm outline-none focus:border-[#d4522e] focus:bg-white" />
          </div>
          <label className="flex cursor-pointer items-center gap-3 rounded-xl border border-[#e6e3db] bg-[#faf9f6] p-3.5">
            <input type="checkbox" checked={startCheckin} onChange={(e) => setStartCheckin(e.target.checked)} className="h-4 w-4 accent-[#d4522e]" />
            <div>
              <div className="text-xs font-bold text-[#18181b]">开课自动开放全班签到</div>
              <div className="text-[11px] text-[#64635e]">学生收到通知后点击「我到了」即可自动记入出勤率</div>
            </div>
          </label>
          {/* 课前个人声纹就绪检查 */}
          {vpInfo?.enrolled ? (
            <div className="flex items-center gap-2.5 rounded-xl border border-[#99f6e4] bg-[#f0fdfa] p-3 text-xs text-[#115e59]">
              <ShieldCheck className="h-4 w-4 shrink-0 text-[#0d9488]" />
              <span>已绑定「<b>{user?.display_name}</b>」个人声纹，进入课堂后自动开启主讲人声纹识别。</span>
            </div>
          ) : (
            <div className="flex items-center justify-between gap-2 rounded-xl border border-[#f4cabd] bg-[#fdf1ec] p-3 text-xs text-[#9a3412]">
              <span className="flex items-center gap-2">
                <AudioWaveform className="h-4 w-4 shrink-0 text-[#d4522e]" />
                尚未注册个人声纹（仍可直接开课）
              </span>
              <button type="button" onClick={() => { setStartModal(null); nav('/voiceprint'); }} className="shrink-0 font-bold text-[#d4522e] hover:underline">
                去注册 →
              </button>
            </div>
          )}
        </div>
      </Modal>

      {/* 课程知识库弹窗 */}
      <Modal
        open={!!kbModal}
        onClose={() => setKbModal(null)}
        title={kbModal ? `课程知识库 · ${kbModal.courseName}` : ''}
        subtitle="支持 PDF / PPTX / DOCX / TXT / MD，用于热词纠错、摘要语义匹配与思维导图。"
      >
        {kbModal && (
          <div>
            <div className="max-h-56 space-y-2 overflow-y-auto">
              {kbModal.docs.map((d) => (
                <div key={d.id} className="flex items-center justify-between rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2.5 text-xs">
                  <div>
                    <div className="font-bold text-[#18181b]">{d.title}</div>
                    <div className="text-[11px] text-[#78716c]">{d.chunk_count} 个语义切片 · {d.engine} · {fmtDateTime(d.created_at)}</div>
                  </div>
                  <button type="button" onClick={() => delKb(d.id)} className="rounded-lg p-1.5 text-[#a8a29e] hover:bg-[#fef2f2] hover:text-[#dc2626]"><Trash2 className="h-4 w-4" /></button>
                </div>
              ))}
              {kbModal.docs.length === 0 && <p className="py-6 text-center text-xs text-[#a8a29e]">暂未上传知识库；未上传时系统也可基于上课全文自动生成摘要与导图。</p>}
            </div>
            <label className="mt-4 flex cursor-pointer flex-col items-center justify-center rounded-2xl border-2 border-dashed border-[#f4cabd] bg-[#fdf1ec]/50 p-5 text-center transition hover:bg-[#fdf1ec]">
              <Upload className="h-6 w-6 text-[#d4522e]" />
              <span className="mt-2 text-xs font-bold text-[#b84221]">{kbModal.uploading ? '正在解析文档并建立 bge 向量索引…' : '点击选择课程资料（PDF / PPTX / DOCX / TXT / MD）'}</span>
              <input
                type="file"
                disabled={kbModal.uploading}
                accept=".pdf,.pptx,.docx,.txt,.md"
                className="hidden"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  e.target.value = '';
                  if (f) uploadKbFile(f);
                }}
              />
            </label>
          </div>
        )}
      </Modal>

      {/* 课程看板弹窗 */}
      <Modal
        open={!!courseBoard}
        onClose={() => setCourseBoard(null)}
        title={courseBoard ? `课程数据看板 · ${courseBoard.course?.name}` : ''}
        subtitle={courseBoard ? `累计 ${courseBoard.summary?.session_count} 节课 · 平均出勤 ${courseBoard.summary?.attendance_rate}% · 知识库 ${courseBoard.summary?.kb_doc_count} 份` : ''}
        maxWidth="max-w-3xl"
      >
        {courseBoard && (
          <div className="space-y-4">
            {(courseBoard.learned_hotwords || []).length > 0 && (
              <div>
                <div className="mb-1.5 text-xs font-bold text-[#57534e]">跨课次沉淀纠错热词</div>
                <div className="flex flex-wrap gap-1.5">
                  {courseBoard.learned_hotwords.map((h: any) => (
                    <span key={h.word} className="rounded-full bg-[#fdf1ec] px-2.5 py-0.5 text-xs font-bold text-[#b84221]">{h.word} ×{h.count}</span>
                  ))}
                </div>
              </div>
            )}
            <div className="space-y-2.5">
              <div className="text-xs font-bold text-[#57534e]">历史课次产出</div>
              {(courseBoard.sessions || []).map((s: any) => (
                <div key={s.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-4 py-3 text-xs">
                  <div>
                    <span className="font-bold text-[#18181b]">{s.title}</span>
                    <span className="ml-2 text-[#78716c]">{fmtDateTime(s.started_at)} · {s.item_count} 句</span>
                  </div>
                  <div className="flex gap-1.5">
                    <button type="button" onClick={() => { setCourseBoard(null); nav(`/sessions/${s.code}/content?tab=summary`); }} className="rounded-lg border border-[#e6e3db] bg-white px-2.5 py-1 font-semibold text-[#d4522e]">重点摘要</button>
                    <button type="button" onClick={() => { setCourseBoard(null); nav(`/sessions/${s.code}/content?tab=full`); }} className="rounded-lg border border-[#e6e3db] bg-white px-2.5 py-1 font-semibold text-[#18181b]">全记录回听</button>
                    <button type="button" onClick={() => { setCourseBoard(null); nav(`/sessions/${s.code}/content?tab=mindmap`); }} className="rounded-lg border border-[#e6e3db] bg-white px-2.5 py-1 font-semibold text-[#0d9488]">思维导图</button>
                  </div>
                </div>
              ))}
              {(courseBoard.sessions || []).length === 0 && <p className="py-6 text-center text-xs text-[#a8a29e]">暂无课次记录</p>}
            </div>
          </div>
        )}
      </Modal>

      {/* 发布任务弹窗 */}
      <Modal
        open={showNewAsg}
        onClose={() => setShowNewAsg(false)}
        title="发布作业 / 随堂测 / 考试"
        maxWidth="max-w-2xl"
        footer={
          <>
            <button type="button" onClick={() => setShowNewAsg(false)} className="rounded-xl px-4 py-2 text-xs font-semibold text-[#78716c]">取消</button>
            <button type="button" onClick={createAssignment} className="rounded-xl bg-[#d4522e] px-5 py-2 text-xs font-bold text-white hover:bg-[#b84221]">立即发布</button>
          </>
        }
      >
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <select value={asgForm.kind} onChange={(e) => setAsgForm({ ...asgForm, kind: e.target.value })} className="rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm">
              <option value="homework">课后作业</option>
              <option value="quiz">随堂练习</option>
              <option value="exam">在线考试</option>
            </select>
            <select value={asgForm.course_id} onChange={(e) => setAsgForm({ ...asgForm, course_id: e.target.value })} className="rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm">
              <option value="">不绑定特定课程</option>
              {(cls?.courses || []).map((co: any) => <option key={co.id} value={co.id}>{co.name}</option>)}
            </select>
          </div>
          <input value={asgForm.title} onChange={(e) => setAsgForm({ ...asgForm, title: e.target.value })} placeholder="任务标题，例如：第 4 章课后练习" className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2 text-sm outline-none focus:border-[#d4522e] focus:bg-white" />
          <textarea value={asgForm.content} onChange={(e) => setAsgForm({ ...asgForm, content: e.target.value })} rows={3} placeholder="题目要求与说明" className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2 text-sm outline-none focus:border-[#d4522e] focus:bg-white" />
          <div className="flex flex-wrap items-center gap-4">
            <input type="datetime-local" value={asgForm.due} onChange={(e) => setAsgForm({ ...asgForm, due: e.target.value })} className="rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-xs" />
            <label className="flex items-center gap-1.5 text-xs text-[#57534e]">
              <input type="checkbox" checked={asgForm.allow_late} onChange={(e) => setAsgForm({ ...asgForm, allow_late: e.target.checked })} className="accent-[#d4522e]" /> 允许逾期补交
            </label>
          </div>
          <div className="border-t border-[#efede6] pt-3">
            <div className="mb-2 flex items-center justify-between">
              <span className="text-xs font-bold text-[#57534e]">结构化题目（可选，客观题自动判分）</span>
              <button
                type="button"
                onClick={() => setAsgQuestions([...asgQuestions, { id: `q${asgQuestions.length + 1}`, type: 'single', prompt: '', options: ['选项A', '选项B', '选项C', '选项D'], answer: '选项A', points: 10 }])}
                className="rounded-lg border border-[#f4cabd] bg-[#fdf1ec] px-2.5 py-1 text-xs font-bold text-[#d4522e]"
              >
                + 添加一题
              </button>
            </div>
            <div className="space-y-2.5">
              {asgQuestions.map((q, idx) => (
                <div key={q.id || idx} className="space-y-2 rounded-xl border border-[#e6e3db] bg-[#faf9f6] p-3">
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-bold">第 {idx + 1} 题</span>
                    <select value={q.type} onChange={(e) => setAsgQuestions((prev) => prev.map((x, i) => (i === idx ? { ...x, type: e.target.value } : x)))} className="rounded-lg border border-[#e6e3db] bg-white px-2 py-1 text-xs">
                      <option value="single">单选</option>
                      <option value="short">简答</option>
                    </select>
                    <input type="number" value={q.points} onChange={(e) => setAsgQuestions((prev) => prev.map((x, i) => (i === idx ? { ...x, points: Number(e.target.value) } : x)))} className="w-16 rounded-lg border border-[#e6e3db] bg-white px-2 py-1 text-xs" />
                    <button type="button" onClick={() => setAsgQuestions((prev) => prev.filter((_, i) => i !== idx))} className="ml-auto text-xs font-semibold text-[#dc2626]">删除</button>
                  </div>
                  <input value={q.prompt} onChange={(e) => setAsgQuestions((prev) => prev.map((x, i) => (i === idx ? { ...x, prompt: e.target.value } : x)))} placeholder="题干" className="w-full rounded-lg border border-[#e6e3db] bg-white px-2.5 py-1.5 text-xs" />
                  {q.type === 'single' && (
                    <>
                      <input value={(q.options || []).join(',')} onChange={(e) => setAsgQuestions((prev) => prev.map((x, i) => (i === idx ? { ...x, options: e.target.value.split(/[,，]/).map((s) => s.trim()) } : x)))} placeholder="选项（逗号分隔）" className="w-full rounded-lg border border-[#e6e3db] bg-white px-2.5 py-1.5 text-xs" />
                      <input value={q.answer} onChange={(e) => setAsgQuestions((prev) => prev.map((x, i) => (i === idx ? { ...x, answer: e.target.value } : x)))} placeholder="正确答案原文" className="w-full rounded-lg border border-[#e6e3db] bg-white px-2.5 py-1.5 text-xs" />
                    </>
                  )}
                </div>
              ))}
            </div>
          </div>
        </div>
      </Modal>

      {/* 任务作答 / 批改弹窗 */}
      <Modal
        open={!!openAsg}
        onClose={() => setOpenAsg(null)}
        title={openAsg?.title || ''}
        subtitle={openAsg ? `${openAsg.kind_label} · 满分 ${openAsg.max_score} 分` : ''}
        maxWidth="max-w-2xl"
      >
        {openAsg && (
          <div>
            <div className="whitespace-pre-wrap rounded-xl border border-[#efede6] bg-[#faf9f6] p-3.5 text-sm text-[#44403c]">{openAsg.content || '请完成以下题目'}</div>
            {isTeacher || user?.role === 'admin' ? (
              <div className="mt-4 space-y-3">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-bold text-[#57534e]">学生提交名单（{submissions.length}）</span>
                  <a href={`/api/assignments/${openAsg.id}/export.csv?token=${encodeURIComponent(getToken())}`} className="text-xs font-bold text-[#d4522e] hover:underline">导出成绩 CSV</a>
                </div>
                {submissions.map((s) => (
                  <div key={s.id} className="space-y-2 rounded-xl border border-[#e6e3db] p-3.5">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-bold text-[#18181b]">{s.name} (@{s.username})</span>
                      <span className={`rounded-full px-2 py-0.5 font-bold ${s.status === 'graded' ? 'bg-[#ecfdf5] text-[#0d9488]' : 'bg-[#fffbeb] text-[#b45309]'}`}>
                        {s.status === 'graded' ? `已批 ${s.score} 分` : '待批改'}
                      </span>
                    </div>
                    {s.content && <div className="whitespace-pre-wrap rounded-lg bg-[#faf9f6] p-2.5 text-xs text-[#44403c]">{s.content}</div>}
                    {Object.keys(s.answers || {}).length > 0 && (
                      <div className="text-xs text-[#64635e]">{Object.entries(s.answers).map(([k, v]) => `${k}: ${v}`).join(' · ')}</div>
                    )}
                    <div className="flex items-center gap-2">
                      <input type="number" placeholder="得分" value={gradeMap[s.student_id]?.score ?? ''} onChange={(e) => setGradeMap({ ...gradeMap, [s.student_id]: { ...(gradeMap[s.student_id] || { feedback: '' }), score: e.target.value } })} className="w-20 rounded-lg border border-[#e6e3db] px-2.5 py-1.5 text-xs" />
                      <input placeholder="老师评语" value={gradeMap[s.student_id]?.feedback ?? ''} onChange={(e) => setGradeMap({ ...gradeMap, [s.student_id]: { ...(gradeMap[s.student_id] || { score: '' }), feedback: e.target.value } })} className="flex-1 rounded-lg border border-[#e6e3db] px-2.5 py-1.5 text-xs" />
                      <button type="button" onClick={() => saveGrade(s.student_id)} className="rounded-lg bg-[#d4522e] px-3 py-1.5 text-xs font-bold text-white hover:bg-[#b84221]">保存</button>
                    </div>
                  </div>
                ))}
                {submissions.length === 0 && <p className="py-6 text-center text-xs text-[#a8a29e]">暂无学生提交</p>}
              </div>
            ) : openAsg.mine ? (
              <div className="mt-4 rounded-xl border border-[#99f6e4] bg-[#f0fdfa] p-4 text-xs">
                <div className="flex items-center gap-2 font-bold text-[#115e59]">
                  <CheckCircle2 className="h-4 w-4 text-[#0d9488]" /> 已提交 · {openAsg.mine.score != null ? `得分 ${openAsg.mine.score} 分` : '等待老师批改'}
                </div>
                {openAsg.mine.feedback && <p className="mt-2 text-[#0f766e]">老师评语：{openAsg.mine.feedback}</p>}
                {openAsg.mine.content && <p className="mt-2 whitespace-pre-wrap text-[#44403c]">我的提交：{openAsg.mine.content}</p>}
                {Object.keys(openAsg.mine.answers || {}).length > 0 && (
                  <div className="mt-2 space-y-1 text-[#44403c]">
                    {Object.entries(openAsg.mine.answers).map(([k, v]) => <div key={k}>• {k}：{String(v)}</div>)}
                  </div>
                )}
              </div>
            ) : (
              <div className="mt-4 space-y-3">
                {(openAsg.questions || []).map((q: any, i: number) => (
                  <div key={q.id} className="rounded-xl border border-[#e6e3db] p-3.5">
                    <div className="text-sm font-bold text-[#18181b]">{i + 1}. {q.prompt}（{q.points} 分）</div>
                    {q.type === 'single' ? (
                      <div className="mt-2 space-y-1.5">
                        {(q.options || []).map((opt: string) => (
                          <label key={opt} className="flex cursor-pointer items-center gap-2 rounded-lg p-1.5 text-xs hover:bg-[#faf9f6]">
                            <input type="radio" name={q.id} checked={myAnswers[q.id] === opt} onChange={() => setMyAnswers({ ...myAnswers, [q.id]: opt })} className="accent-[#d4522e]" />
                            <span>{opt}</span>
                          </label>
                        ))}
                      </div>
                    ) : (
                      <textarea rows={3} value={myAnswers[q.id] || ''} onChange={(e) => setMyAnswers({ ...myAnswers, [q.id]: e.target.value })} className="mt-2 w-full rounded-lg border border-[#e6e3db] p-2 text-xs" placeholder="请输入解答" />
                    )}
                  </div>
                ))}
                {(openAsg.questions || []).length === 0 && (
                  <textarea rows={5} value={myTextAns} onChange={(e) => setMyTextAns(e.target.value)} className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] p-3 text-sm outline-none focus:border-[#d4522e] focus:bg-white" placeholder="在此输入作业解答内容…" />
                )}
                <div className="flex justify-end">
                  <button type="button" onClick={submitAsg} className="rounded-xl bg-[#d4522e] px-5 py-2 text-xs font-bold text-white hover:bg-[#b84221]">提交作答</button>
                </div>
              </div>
            )}
          </div>
        )}
      </Modal>

      <ConfirmDialog
        open={!!confirmState}
        title={confirmState?.title || ''}
        description={confirmState?.description || ''}
        danger={confirmState?.danger}
        confirmLabel={confirmState?.confirmLabel}
        onConfirm={() => confirmState?.onConfirm()}
        onCancel={() => setConfirmState(null)}
      />

      {toast && <div className="fixed bottom-6 left-1/2 z-50 -translate-x-1/2 rounded-full bg-[#121316] px-5 py-2.5 text-xs font-bold text-white shadow-xl">{toast}</div>}
    </AppShell>
  );
}
