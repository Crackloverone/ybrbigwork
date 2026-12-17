import { useEffect, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import {
  Mic, MicOff, Square, Pause, Play, CheckCircle2, Users,
  Hand, Send, Radio, FileText, Shield, ShieldOff, Zap,
  MessageSquare, Bell, ListChecks, Megaphone, ArrowLeft, Check,
  AudioWaveform, RefreshCw, Maximize2, Minimize2
} from 'lucide-react';
import { AppShell } from '../components/AppShell';
import { ConfirmDialog, Modal } from '../components/Modal';
import { api, fmtClock, getToken, getUser, wsUrl } from '../lib/api';
import { listMicDevices, PcmMicStreamer } from '../lib/audio';

interface LiveLine {
  id: string;
  text: string;
  speaker: string;
  rescore?: string;
}

const IDLE_WAVE = Array.from({ length: 16 }, () => 12);

export function ClassroomPage() {
  const { code = '' } = useParams();
  const nav = useNavigate();
  const user = getUser();

  const wsRef = useRef<WebSocket | null>(null);
  const micRef = useRef<PcmMicStreamer | null>(null);
  const holdMicRef = useRef<PcmMicStreamer | null>(null);
  const unmountedRef = useRef(false);
  const statusRef = useRef<'ready' | 'live' | 'paused' | 'ended'>('ready');
  const roleRef = useRef<'teacher' | 'student'>('student');
  const reconnectTimerRef = useRef<number | null>(null);
  const holdingCmdRef = useRef(false);
  const holdingStuRef = useRef(false);

  const [role, setRole] = useState<'teacher' | 'student'>('student');
  const [connected, setConnected] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);
  const [session, setSession] = useState<any>(null);
  const [status, setStatus] = useState<'ready' | 'live' | 'paused' | 'ended'>('ready');
  const [clock, setClock] = useState(0);
  const [recording, setRecording] = useState(true);
  const [fastMode, setFastMode] = useState(true);
  const [waveBars, setWaveBars] = useState<number[]>(IDLE_WAVE);
  const [micDevices, setMicDevices] = useState<MediaDeviceInfo[]>([]);
  const [selectedMic, setSelectedMic] = useState('');

  // 严格近三行实时字幕
  const [finalLines, setFinalLines] = useState<LiveLine[]>([]);
  const [partial, setPartial] = useState<{ committed: string; tail: string; text: string } | null>(null);
  const [fontScale, setFontScale] = useState<'md' | 'lg' | 'xl'>('lg');
  const [focusMode, setFocusMode] = useState(false);

  // 课堂互动与声纹状态
  const [vpStatus, setVpStatus] = useState<{ ready?: boolean; bound?: boolean; owner_name?: string; peer_count?: number } | null>(null);
  const [attendance, setAttendance] = useState<any>(null);
  const [onlineStudents, setOnlineStudents] = useState<any[]>([]);
  const [tasks, setTasks] = useState<any[]>([]);
  const [metrics, setMetrics] = useState<any>({});
  const [asrInfo, setAsrInfo] = useState<any>(null);
  const [quiz, setQuiz] = useState<any>(null);
  const [quizCorrectPick, setQuizCorrectPick] = useState<number>(0);
  const [announces, setAnnounces] = useState<any[]>([]);
  const [feedback, setFeedback] = useState({ understood: 0, confused: 0, repeat: 0 });
  const [toast, setToast] = useState('');

  // 教师工具状态
  const [consoleTab, setConsoleTab] = useState<'tasks' | 'checkin' | 'quiz' | 'announce'>('tasks');
  const [pubModal, setPubModal] = useState<any>(null);
  const [pubTitle, setPubTitle] = useState('');
  const [pubText, setPubText] = useState('');
  const [pubDue, setPubDue] = useState('');
  const [manualTask, setManualTask] = useState('');
  const [announceText, setAnnounceText] = useState('');
  const [quizForm, setQuizForm] = useState({ q: '', a: '', b: '', c: '', d: '' });
  const [voiceCmdActive, setVoiceCmdActive] = useState(false);
  const [confirmEnd, setConfirmEnd] = useState(false);

  // 学生工具状态
  const [myChecked, setMyChecked] = useState<string>('');
  const [handUp, setHandUp] = useState(false);
  const [askInput, setAskInput] = useState('');
  const [holdingVoice, setHoldingVoice] = useState(false);
  const [privateAnswers, setPrivateAnswers] = useState<any[]>([]);

  const flash = (m: string) => { setToast(m); window.setTimeout(() => setToast(''), 3000); };

  const sendWs = (payload: any) => {
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify(payload));
      return true;
    }
    return false;
  };

  // 1 秒本地平滑计时器
  useEffect(() => {
    statusRef.current = status;
    if (status !== 'live') return;
    const t = window.setInterval(() => setClock((c) => c + 1), 1000);
    return () => window.clearInterval(t);
  }, [status]);

  // WebSocket 连接与自动重连
  const connectWs = () => {
    if (unmountedRef.current || !user) return;
    if (reconnectTimerRef.current) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
    try { wsRef.current?.close(); } catch {}

    const ws = new WebSocket(wsUrl(`/ws/classroom/${encodeURIComponent(code)}?token=${encodeURIComponent(getToken())}`));
    wsRef.current = ws;

    ws.onopen = () => {
      setConnected(true);
      setReconnecting(false);
    };

    ws.onclose = (ev) => {
      setConnected(false);
      micRef.current?.stop();
      setWaveBars(IDLE_WAVE);
      if (!unmountedRef.current && statusRef.current !== 'ended' && ev.code !== 4401 && ev.code !== 4403 && ev.code !== 4404) {
        setReconnecting(true);
        reconnectTimerRef.current = window.setTimeout(connectWs, 2500);
      }
    };

    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      switch (msg.type) {
        case 'init': {
          roleRef.current = msg.role;
          setRole(msg.role);
          setSession(msg.session);
          setStatus(msg.session.status);
          statusRef.current = msg.session.status;
          setClock(msg.session.clock || 0);
          setRecording(msg.session.recording !== false);
          setAttendance(msg.attendance);
          setOnlineStudents(msg.online_students || []);
          setTasks(msg.tasks || []);
          setMetrics(msg.metrics || {});
          setAsrInfo(msg.asr || null);
          setVpStatus(msg.voiceprint || null);
          setQuiz(msg.quiz || null);
          setAnnounces(msg.announces || []);
          setFeedback(msg.feedback || { understood: 0, confused: 0, repeat: 0 });
          const recent = (msg.items || []).slice(-3).map((it: any) => ({
            id: it.id, text: it.text, speaker: it.speaker, rescore: it.rescore,
          }));
          setFinalLines(recent);
          if (msg.role === 'student' && msg.attendance?.records) {
            const me = msg.attendance.records.find((r: any) => r.student_id === user.id);
            setMyChecked(me && me.status !== 'absent' ? me.status : '');
          }
          break;
        }
        case 'partial':
          setPartial({ committed: msg.committed || '', tail: msg.tail || '', text: msg.text || '' });
          break;
        case 'item':
          setPartial(null);
          setFinalLines((prev) => [...prev, { id: msg.item.id, text: msg.item.text, speaker: msg.item.speaker, rescore: msg.item.rescore }].slice(-3));
          break;
        case 'item_update':
          setFinalLines((prev) => prev.map((ln) => (ln.id === msg.item.id ? { ...ln, text: msg.item.text, speaker: msg.item.speaker, rescore: msg.item.rescore } : ln)));
          break;
        case 'status':
          setStatus(msg.status);
          statusRef.current = msg.status;
          if (msg.clock != null) setClock(msg.clock);
          if (msg.metrics) setMetrics(msg.metrics);
          if (msg.status === 'ended') {
            micRef.current?.stop();
            setWaveBars(IDLE_WAVE);
            flash('已下课，系统正在后台匹配知识库并生成重点摘要与思维导图…');
          }
          break;
        case 'metrics':
          setMetrics(msg.metrics || {});
          if (msg.clock != null) setClock(msg.clock);
          break;
        case 'voiceprint':
          setVpStatus(msg.voiceprint || null);
          break;
        case 'recording':
          setRecording(!!msg.on);
          flash(msg.on ? '已恢复课堂记录' : '已切换为不记录模式（字幕照常，不留档）');
          break;
        case 'attendance':
          setAttendance(msg.attendance);
          // 修复：当老师手动补签或修改考勤时，学生端立即同步 myChecked 状态
          if (roleRef.current === 'student' && msg.attendance?.records) {
            const me = msg.attendance.records.find((r: any) => r.student_id === user.id);
            setMyChecked(me && me.status !== 'absent' ? me.status : '');
          }
          break;
        case 'checkin_ok':
          setMyChecked(msg.status);
          flash(msg.status === 'present' ? '签到成功！已记为到课' : '已登记请假');
          break;
        case 'online': {
          const list: any[] = msg.online_students || [];
          setOnlineStudents(list);
          if (roleRef.current === 'student') {
            const me = list.find((s) => s.id === user.id);
            if (me) setHandUp(!!me.hand);
          }
          break;
        }
        case 'task_captured':
          setTasks((prev) => [msg.task, ...prev.filter((t) => t.id !== msg.task.id)]);
          flash(`语音捕获新${msg.task.kind === 'homework' ? '作业' : msg.task.kind === 'quiz' ? '随堂练习' : '点名'}，请核对后发布`);
          break;
        case 'task_updated':
          setTasks((prev) => prev.map((t) => (t.id === msg.task.id ? msg.task : t)));
          break;
        case 'task_published':
          // 修复：学生端原本不含待发布任务，此处改为 upsert，确保学生端立刻出现已发布作业！
          setTasks((prev) => {
            const exists = prev.some((t) => t.id === msg.task.id);
            const normalized = {
              id: msg.task.id,
              kind: msg.task.kind,
              title: msg.task.title,
              polished_text: msg.task.text,
              raw_text: msg.task.text,
              due_text: msg.task.due || '',
              status: 'published',
            };
            return exists
              ? prev.map((t) => (t.id === msg.task.id ? { ...t, ...normalized } : t))
              : [normalized, ...prev];
          });
          flash(`老师发布了：${msg.task.title}`);
          break;
        case 'quiz':
          setQuiz(msg.quiz);
          setQuizCorrectPick(0);
          break;
        case 'announce':
          setAnnounces((prev) => [msg.item, ...prev].slice(0, 5));
          flash(`班级公告：${msg.item.text}`);
          break;
        case 'feedback':
          setFeedback(msg.feedback);
          break;
        case 'private_answer':
          setPrivateAnswers((prev) => [msg, ...prev].slice(0, 8));
          break;
        case 'voice_cmd_result':
          flash(msg.message || '语音指令已处理');
          break;
        case 'content_ready':
          flash('课后重点摘要与思维导图已生成完毕，点击右上角「上课内容」查看！');
          break;
        case 'toast':
        case 'error':
          flash(msg.message || '提示');
          break;
      }
    };
  };

  useEffect(() => {
    unmountedRef.current = false;
    if (!user) { nav('/login'); return; }
    listMicDevices().then(setMicDevices).catch(() => {});
    connectWs();
    const ping = window.setInterval(() => sendWs({ type: 'ping' }), 20000);
    return () => {
      unmountedRef.current = true;
      window.clearInterval(ping);
      if (reconnectTimerRef.current) window.clearTimeout(reconnectTimerRef.current);
      micRef.current?.stop();
      holdMicRef.current?.stop();
      try { wsRef.current?.close(); } catch {}
    };
  }, [code]);

  // 老师开启 / 恢复上课麦克风
  const startLecture = async () => {
    try {
      if (!micRef.current) micRef.current = new PcmMicStreamer();
      micRef.current.stop();
      await micRef.current.start(
        (buf) => { if (wsRef.current?.readyState === WebSocket.OPEN) wsRef.current.send(buf); },
        (_rms, bars) => setWaveBars(bars.slice(0, 16)),
        selectedMic || undefined
      );
      sendWs({ type: 'start' });
    } catch (err: any) {
      flash(`麦克风启动失败：${err.message}（可点击「演练课稿」无麦演示）`);
    }
  };

  const pauseLecture = () => {
    micRef.current?.stop();
    setWaveBars(IDLE_WAVE);
    sendWs({ type: 'pause' });
  };

  const confirmStopLecture = () => {
    setConfirmEnd(false);
    micRef.current?.stop();
    setWaveBars(IDLE_WAVE);
    sendWs({ type: 'stop' });
  };

  const triggerDemo = async () => {
    try {
      await api(`/api/sessions/${code}/demo`, { method: 'POST' });
      flash('已启动无麦演练课稿，请观察上方三行实时字幕与任务自动捕获');
    } catch (e: any) {
      flash(e.message);
    }
  };

  // 修复：单源无串音按住说语音指令（使用 Pointer Events + 暂停主麦转发）
  const startVoiceCmd = async () => {
    if (holdingCmdRef.current) return;
    holdingCmdRef.current = true;
    setVoiceCmdActive(true);
    if (micRef.current?.isRunning) micRef.current.paused = true;
    sendWs({ type: 'voice_cmd_start' });
    try {
      if (!holdMicRef.current) holdMicRef.current = new PcmMicStreamer();
      await holdMicRef.current.start((buf) => {
        if (holdingCmdRef.current && wsRef.current?.readyState === WebSocket.OPEN) {
          wsRef.current.send(buf);
        }
      }, undefined, selectedMic || undefined);
      // 若在 getUserMedia 期间用户已经松手，立即停止
      if (!holdingCmdRef.current) {
        holdMicRef.current.stop();
      }
    } catch (e: any) {
      holdingCmdRef.current = false;
      setVoiceCmdActive(false);
      if (micRef.current?.isRunning) micRef.current.paused = false;
      flash('麦克风不可用：' + e.message);
    }
  };

  const endVoiceCmd = () => {
    if (!holdingCmdRef.current) return;
    holdingCmdRef.current = false;
    setVoiceCmdActive(false);
    holdMicRef.current?.stop();
    sendWs({ type: 'voice_cmd_end' });
    if (micRef.current?.isRunning) micRef.current.paused = false;
  };

  // 修复：学生按住低声提问 / 公开发言（防快点漏关麦）
  const meOnline = onlineStudents.find((s) => s.id === user?.id);
  const startStudentVoice = async () => {
    if (holdingStuRef.current) return;
    holdingStuRef.current = true;
    setHoldingVoice(true);
    sendWs({ type: 'student_voice_start', public: !!meOnline?.invited });
    try {
      if (!holdMicRef.current) holdMicRef.current = new PcmMicStreamer();
      await holdMicRef.current.start((buf) => {
        if (holdingStuRef.current && wsRef.current?.readyState === WebSocket.OPEN) {
          wsRef.current.send(buf);
        }
      });
      if (!holdingStuRef.current) {
        holdMicRef.current.stop();
      }
    } catch {
      holdingStuRef.current = false;
      setHoldingVoice(false);
      flash('无法访问麦克风，请授权麦克风或直接使用右侧文字追问');
    }
  };

  const endStudentVoice = () => {
    if (!holdingStuRef.current) return;
    holdingStuRef.current = false;
    setHoldingVoice(false);
    holdMicRef.current?.stop();
    sendWs({ type: 'student_voice_end' });
  };

  const confirmPublishTask = async () => {
    if (!pubModal) return;
    try {
      await api(`/api/sessions/${code}/tasks/${pubModal.id}/publish`, {
        method: 'POST',
        json: { title: pubTitle.trim(), text: pubText.trim(), due: pubDue.trim() },
      });
      setPubModal(null);
      flash('已正式发布给全班学生，并写入班级作业表！');
    } catch (e: any) {
      flash(e.message);
    }
  };

  const ignoreTask = async (tid: string) => {
    await api(`/api/sessions/${code}/tasks/${tid}/ignore`, { method: 'POST' });
    setTasks((prev) => prev.map((t) => (t.id === tid ? { ...t, status: 'ignored' } : t)));
  };

  // 严格组装近三行字幕（绝不超过 3 行）
  const displayRows: { key: string; isLive: boolean; committed?: string; tail?: string; text?: string; speaker?: string; rescore?: string }[] = [];
  if (partial && partial.text) {
    const prev2 = finalLines.slice(-2);
    while (prev2.length < 2) prev2.unshift({ id: `pad-${prev2.length}`, text: '', speaker: '' });
    prev2.forEach((l) => displayRows.push({ key: l.id, isLive: false, text: l.text, speaker: l.speaker, rescore: l.rescore }));
    displayRows.push({ key: 'live-now', isLive: true, committed: partial.committed, tail: partial.tail, text: partial.text, speaker: '师' });
  } else {
    const last3 = finalLines.slice(-3);
    while (last3.length < 3) last3.unshift({ id: `pad-${last3.length}`, text: '', speaker: '' });
    last3.forEach((l) => displayRows.push({ key: l.id, isLive: false, text: l.text, speaker: l.speaker, rescore: l.rescore }));
  }

  const fontCls = fontScale === 'xl' ? 'text-2xl sm:text-3xl' : fontScale === 'lg' ? 'text-xl sm:text-2xl' : 'text-base sm:text-lg';
  const pendingTasks = tasks.filter((t) => t.status === 'pending');

  return (
    <AppShell
      title={session?.title || `实时课堂 ${code}`}
      subtitle={`课程码 ${code} · ${status === 'live' ? '授课进行中' : status === 'paused' ? '已暂停' : status === 'ended' ? '已下课' : '待开讲'}`}
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => nav(session?.class_id ? `/classes/${session.class_id}` : '/portal')}
            className="inline-flex items-center gap-1 rounded-xl border border-[#e6e3db] bg-white px-3 py-1.5 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]"
          >
            <ArrowLeft className="h-3.5 w-3.5" /> 班级
          </button>
          <span className="rounded-xl border border-[#e6e3db] bg-white px-3 py-1.5 font-mono text-xs font-extrabold text-[#18181b] tabular-nums">
            {fmtClock(clock)}
          </span>
          <button
            type="button"
            onClick={() => setFocusMode((v) => !v)}
            className={`inline-flex items-center gap-1 rounded-xl border px-3 py-1.5 text-xs font-semibold ${
              focusMode ? 'border-[#d4522e] bg-[#fdf1ec] text-[#b84221]' : 'border-[#e6e3db] bg-white text-[#57534e]'
            }`}
          >
            {focusMode ? <Minimize2 className="h-3.5 w-3.5" /> : <Maximize2 className="h-3.5 w-3.5" />}
            {focusMode ? '退出专注' : '专注字幕'}
          </button>
          <button
            type="button"
            onClick={() => nav(`/sessions/${code}/content`)}
            className="inline-flex items-center gap-1.5 rounded-xl bg-[#121316] px-3.5 py-1.5 text-xs font-bold text-white hover:bg-[#d4522e]"
          >
            <FileText className="h-3.5 w-3.5" /> 上课内容
          </button>
        </div>
      }
    >
      {/* 断线重连提示条 */}
      {!connected && (
        <div className="mb-4 flex items-center justify-between rounded-xl border border-[#fecaca] bg-[#fef2f2] px-4 py-2.5 text-xs font-semibold text-[#dc2626]">
          <span>{reconnecting ? '实时课堂通道暂时断开，正在自动重连…' : '未连接到实时课堂通道'}</span>
          <button type="button" onClick={connectWs} className="inline-flex items-center gap-1 rounded-lg bg-[#dc2626] px-3 py-1 text-white">
            <RefreshCw className="h-3 w-3" /> 立即重连
          </button>
        </div>
      )}

      {/* 最新班级公告 */}
      {announces.length > 0 && (
        <div className="mb-4 flex items-center gap-2.5 rounded-xl border border-[#fde68a] bg-[#fffbeb] px-4 py-2.5 text-xs text-[#92400e]">
          <Megaphone className="h-4 w-4 shrink-0 text-[#d97706]" />
          <span className="font-bold">班级公告：</span>
          <span>{announces[0].text}</span>
          <span className="ml-auto font-mono text-[11px] opacity-75">{announces[0].time}</span>
        </div>
      )}

      <div className={`grid grid-cols-1 gap-5 ${focusMode ? '' : 'lg:grid-cols-12'}`}>
        {/* 左 / 主演播区 */}
        <div className={`space-y-5 ${focusMode ? '' : 'lg:col-span-8'}`}>
          {/* ⭐ 曜石暗色近三行实时字幕演播舞台 */}
          <section className="overflow-hidden rounded-2xl border border-[#27272a] bg-[#121316] text-white shadow-xl">
            {/* 舞台顶栏：指标 + 独立声纹身份状态 + 字号 */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.08] px-5 py-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="inline-flex items-center gap-1.5 rounded-full bg-[#d4522e] px-3 py-1 text-[11px] font-bold text-white">
                  <Radio className="h-3 w-3" /> 近三行实时字幕
                </span>
                {/* 声纹身份护航状态（独立于声纹中心绑定，课上自动加载） */}
                {vpStatus?.bound ? (
                  <span className="inline-flex items-center gap-1.5 rounded-full bg-[#0d9488]/20 px-2.5 py-1 text-[11px] font-bold text-[#5eead4]">
                    <AudioWaveform className="h-3 w-3" /> 声纹护航 · {vpStatus.owner_name}
                  </span>
                ) : role === 'teacher' ? (
                  <button
                    type="button"
                    onClick={() => nav('/voiceprint')}
                    className="inline-flex items-center gap-1 rounded-full border border-white/15 bg-white/5 px-2.5 py-1 text-[11px] font-semibold text-[#fdba74] hover:bg-white/10"
                  >
                    <AudioWaveform className="h-3 w-3" /> 未绑声纹 · 去声纹中心注册
                  </button>
                ) : null}
                {!recording && (
                  <span className="rounded-full bg-[#dc2626]/25 px-2.5 py-1 text-[11px] font-bold text-[#fca5a5]">停记模式</span>
                )}
              </div>

              <div className="flex items-center gap-2">
                {metrics.first_char_p50_ms > 0 && (
                  <span className="hidden rounded-md bg-white/[0.06] px-2 py-1 font-mono text-[11px] font-bold text-[#5eead4] sm:inline">
                    首字 {metrics.first_char_p50_ms}ms
                  </span>
                )}
                <span className="hidden rounded-md bg-white/[0.06] px-2 py-1 text-[11px] text-[#a8a29e] md:inline">
                  {asrInfo?.streaming?.ready ? '流式+精校' : '离线定稿'} · 热词 {metrics.hotword_count ?? session?.hotwords?.length ?? 0}
                </span>
                <div className="flex rounded-lg border border-white/10 bg-white/[0.05] p-0.5 text-[11px]">
                  {(['md', 'lg', 'xl'] as const).map((sz) => (
                    <button
                      key={sz}
                      type="button"
                      onClick={() => setFontScale(sz)}
                      className={`rounded-md px-2 py-0.5 font-bold ${fontScale === sz ? 'bg-[#d4522e] text-white' : 'text-[#a8a29e]'}`}
                    >
                      {sz === 'md' ? '标准' : sz === 'lg' ? '大字' : '特大'}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {/* 严控三行字幕正文区 */}
            <div className="space-y-3 px-6 py-6">
              {displayRows.map((r, idx) => {
                const isEmpty = !r.text;
                return (
                  <div
                    key={r.key}
                    className={`flex min-h-15 items-center gap-3 rounded-xl px-4 py-3 transition-all ${
                      r.isLive
                        ? 'border-l-4 border-[#d4522e] bg-white/[0.09] font-semibold text-white'
                        : isEmpty
                          ? 'bg-white/[0.02] text-[#52525b]'
                          : idx === 1
                            ? 'bg-white/[0.05] text-[#e4e4e7]'
                            : 'bg-white/[0.03] text-[#a1a1aa]'
                    }`}
                  >
                    {!isEmpty && (
                      <span className={`shrink-0 rounded-md px-2 py-0.5 text-[11px] font-bold ${
                        r.speaker === '生' ? 'bg-[#0d9488]/25 text-[#5eead4]'
                        : r.speaker === '他' ? 'bg-[#f59e0b]/25 text-[#fcd34d]'
                        : 'bg-[#d4522e]/25 text-[#fda486]'
                      }`}>
                        {r.speaker || '师'}
                      </span>
                    )}
                    <div className={`flex-1 break-words leading-relaxed ${fontCls}`}>
                      {isEmpty ? (
                        <span className="text-sm font-normal text-[#71717a]">
                          {idx === 0 && finalLines.length === 0
                            ? (role === 'teacher' ? '点击下方「开始开麦上课」或「演练课稿」，近三行实时字幕将逐字滚动呈现…' : '等待老师开讲，字幕实时推送…')
                            : '\u00A0'}
                        </span>
                      ) : r.isLive ? (
                        <>
                          <span>{r.committed}</span>
                          <span className="font-normal text-[#a1a1aa]">{r.tail}</span>
                          <span className="ml-1 inline-block h-4 w-0.5 animate-pulse bg-[#d4522e] align-middle" />
                        </>
                      ) : (
                        <span>{r.text}</span>
                      )}
                    </div>
                    {!r.isLive && r.rescore === 'changed' && (
                      <span className="shrink-0 rounded bg-[#0d9488]/20 px-1.5 py-0.5 text-[10px] font-bold text-[#5eead4]">精校</span>
                    )}
                  </div>
                );
              })}
            </div>

            {/* 老师端演播控制坞 */}
            {role === 'teacher' && (
              <div className="space-y-3 border-t border-white/[0.08] bg-[#181a1f] px-6 py-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="flex flex-wrap items-center gap-2">
                    {status !== 'live' ? (
                      <button
                        type="button"
                        onClick={startLecture}
                        disabled={status === 'ended'}
                        className="inline-flex items-center gap-2 rounded-xl bg-[#d4522e] px-5 py-2.5 text-xs font-bold text-white shadow-lg shadow-[#d4522e]/25 hover:bg-[#b84221] disabled:opacity-40"
                      >
                        <Mic className="h-4 w-4" /> {status === 'paused' ? '继续开麦上课' : '开始开麦上课'}
                      </button>
                    ) : (
                      <button type="button" onClick={pauseLecture} className="inline-flex items-center gap-2 rounded-xl bg-[#d97706] px-5 py-2.5 text-xs font-bold text-white hover:bg-[#b45309]">
                        <Pause className="h-4 w-4" /> 暂停讲课
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => setConfirmEnd(true)}
                      disabled={status === 'ended'}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-[#dc2626]/40 bg-[#dc2626]/15 px-4 py-2.5 text-xs font-bold text-[#fca5a5] hover:bg-[#dc2626]/25 disabled:opacity-40"
                    >
                      <Square className="h-3.5 w-3.5" /> 结束并生成摘要导图
                    </button>
                    <button
                      type="button"
                      onClick={triggerDemo}
                      disabled={status === 'ended'}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-white/15 bg-white/[0.06] px-3.5 py-2.5 text-xs font-bold text-white hover:bg-white/10 disabled:opacity-40"
                    >
                      <Play className="h-3.5 w-3.5 text-[#5eead4]" /> 演练课稿
                    </button>
                  </div>

                  {/* 实时波形与麦选择 */}
                  <div className="flex items-center gap-3">
                    <div className="flex h-6 items-end gap-0.5">
                      {waveBars.map((h, i) => (
                        <div
                          key={i}
                          className={`w-1 rounded-full transition-all duration-75 ${status === 'live' ? 'bg-[#14b8a6]' : 'bg-white/15'}`}
                          style={{ height: `${Math.max(15, Math.min(100, h))}%` }}
                        />
                      ))}
                    </div>
                    <select
                      value={selectedMic}
                      onChange={(e) => setSelectedMic(e.target.value)}
                      className="max-w-44 rounded-lg border border-white/15 bg-white/10 px-2.5 py-1.5 text-xs text-white"
                    >
                      <option value="" className="text-black">默认麦克风</option>
                      {micDevices.map((d) => <option key={d.deviceId} value={d.deviceId} className="text-black">{d.label || '麦克风'}</option>)}
                    </select>
                  </div>
                </div>

                {/* 语音交互小功能栏 */}
                <div className="flex flex-wrap items-center gap-2 border-t border-white/[0.06] pt-3 text-xs">
                  <button
                    type="button"
                    onPointerDown={startVoiceCmd}
                    onPointerUp={endVoiceCmd}
                    onPointerCancel={endVoiceCmd}
                    onPointerLeave={() => { if (holdingCmdRef.current) endVoiceCmd(); }}
                    className={`inline-flex select-none items-center gap-1.5 rounded-lg px-3.5 py-1.5 font-bold transition ${
                      voiceCmdActive ? 'bg-[#dc2626] text-white' : 'border border-white/15 bg-white/10 text-[#fda486] hover:bg-white/15'
                    }`}
                  >
                    <Mic className="h-3.5 w-3.5" /> {voiceCmdActive ? '松开执行指令…' : '按住说语音指令（划重点 / 开启签到 / 布置作业）'}
                  </button>
                  <button
                    type="button"
                    onClick={() => sendWs({ type: 'toggle_recording', on: !recording })}
                    className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 font-semibold ${
                      recording ? 'border-[#0d9488]/40 bg-[#0d9488]/15 text-[#5eead4]' : 'border-[#dc2626]/40 bg-[#dc2626]/15 text-[#fca5a5]'
                    }`}
                  >
                    {recording ? <Shield className="h-3.5 w-3.5" /> : <ShieldOff className="h-3.5 w-3.5" />}
                    {recording ? '正常记录中' : '已停记（保护隐私）'}
                  </button>
                  <button
                    type="button"
                    onClick={() => { const next = !fastMode; setFastMode(next); sendWs({ type: 'toggle_fast', fast: next }); }}
                    className={`inline-flex items-center gap-1 rounded-lg border px-3 py-1.5 font-semibold ${
                      fastMode ? 'border-[#d4522e]/40 bg-[#d4522e]/15 text-[#fda486]' : 'border-white/15 bg-white/5 text-[#a8a29e]'
                    }`}
                  >
                    <Zap className="h-3.5 w-3.5" /> 低延迟 {fastMode ? '开' : '关'}
                  </button>
                </div>
              </div>
            )}
          </section>

          {/* 学生端：签到卡 + 无声反馈 + 低声私密 RAG 提问 */}
          {role === 'student' && (
            <>
              {attendance?.open && !myChecked && (
                <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border-2 border-[#d4522e] bg-[#fdf1ec] p-5">
                  <div>
                    <div className="text-base font-extrabold text-[#18181b]">老师正在发起课堂签到</div>
                    <p className="mt-0.5 text-xs text-[#64635e]">点击右侧「我到了」立即完成本节课出勤打卡。</p>
                  </div>
                  <div className="flex items-center gap-2">
                    <button type="button" onClick={() => sendWs({ type: 'checkin' })} className="rounded-xl bg-[#d4522e] px-5 py-2.5 text-sm font-extrabold text-white shadow-sm hover:bg-[#b84221]">
                      ✓ 我到了（立即签到）
                    </button>
                    <button type="button" onClick={() => sendWs({ type: 'leave', note: '课堂请假' })} className="rounded-xl border border-[#e6e3db] bg-white px-3.5 py-2.5 text-xs font-bold text-[#57534e] hover:bg-[#faf9f6]">
                      请假
                    </button>
                  </div>
                </div>
              )}
              {myChecked && (
                <div className="flex items-center gap-2 rounded-xl border border-[#99f6e4] bg-[#f0fdfa] px-4 py-3 text-xs font-bold text-[#0f766e]">
                  <CheckCircle2 className="h-4 w-4 text-[#0d9488]" />
                  {myChecked === 'present' ? '本节课你已完成签到（已到课）' : myChecked === 'late' ? '已登记（迟到）' : '已登记请假'}
                </div>
              )}

              <div className="space-y-4 rounded-2xl border border-[#e6e3db] bg-white p-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <button type="button" onClick={() => { sendWs({ type: 'feedback', kind: 'understood' }); flash('已反馈：听懂了'); }} className="rounded-xl border border-[#99f6e4] bg-[#f0fdfa] px-3.5 py-1.5 text-xs font-bold text-[#0f766e] hover:bg-[#ccfbf1]">✓ 听懂了</button>
                    <button type="button" onClick={() => { sendWs({ type: 'feedback', kind: 'confused' }); flash('已匿名提醒老师：这里没听懂'); }} className="rounded-xl border border-[#fecaca] bg-[#fef2f2] px-3.5 py-1.5 text-xs font-bold text-[#dc2626] hover:bg-[#fee2e2]">? 没听懂</button>
                    <button type="button" onClick={() => { sendWs({ type: 'feedback', kind: 'repeat' }); flash('已提醒老师：请再讲一遍'); }} className="rounded-xl border border-[#f4cabd] bg-[#fdf1ec] px-3.5 py-1.5 text-xs font-bold text-[#b84221] hover:bg-[#fae2d7]">↺ 再说一遍</button>
                  </div>
                  <button
                    type="button"
                    onClick={() => { const next = !handUp; setHandUp(next); sendWs({ type: 'raise_hand', on: next }); }}
                    className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 text-xs font-bold ${
                      meOnline?.invited ? 'bg-[#0d9488] text-white' : handUp ? 'bg-[#d97706] text-white' : 'border border-[#e6e3db] bg-[#faf9f6] text-[#18181b]'
                    }`}
                  >
                    <Hand className="h-3.5 w-3.5" /> {meOnline?.invited ? '老师点你发言！' : handUp ? '已举手（点击放下）' : '举手发言'}
                  </button>
                </div>

                <div className="flex flex-wrap items-center gap-2 border-t border-[#efede6] pt-3.5">
                  <button
                    type="button"
                    onPointerDown={startStudentVoice}
                    onPointerUp={endStudentVoice}
                    onPointerCancel={endStudentVoice}
                    onPointerLeave={() => { if (holdingStuRef.current) endStudentVoice(); }}
                    className={`inline-flex select-none items-center gap-2 rounded-xl px-4 py-2.5 text-xs font-bold text-white shadow-sm ${
                      holdingVoice ? 'bg-[#dc2626]' : meOnline?.invited ? 'bg-[#0d9488]' : 'bg-[#d4522e] hover:bg-[#b84221]'
                    }`}
                  >
                    {holdingVoice ? <MicOff className="h-4 w-4" /> : <Mic className="h-4 w-4" />}
                    {holdingVoice ? '松开发送…' : meOnline?.invited ? '按住公开发言（全班可见）' : '按住低声追问（仅自己可见）'}
                  </button>
                  <div className="flex flex-1 items-center gap-2">
                    <input
                      value={askInput}
                      onChange={(e) => setAskInput(e.target.value)}
                      onKeyDown={(e) => { if (e.key === 'Enter' && askInput.trim()) { sendWs({ type: 'ask_text', text: askInput.trim() }); setAskInput(''); } }}
                      placeholder="或输入文字私密追问（结合本课记录 + 知识库 RAG 解答）…"
                      className="flex-1 rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2 text-xs outline-none focus:border-[#d4522e] focus:bg-white"
                    />
                    <button
                      type="button"
                      onClick={() => { if (askInput.trim()) { sendWs({ type: 'ask_text', text: askInput.trim() }); setAskInput(''); } }}
                      className="rounded-xl bg-[#121316] p-2.5 text-white hover:bg-[#d4522e]"
                    >
                      <Send className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>

                {privateAnswers.length > 0 && (
                  <div className="space-y-2 border-t border-[#efede6] pt-3">
                    {privateAnswers.map((a, i) => (
                      <div key={i} className="rounded-xl border border-[#e6e3db] bg-[#faf9f6] p-3.5 text-xs">
                        <div className="font-bold text-[#18181b]">问：{a.question}</div>
                        <div className="mt-1 leading-relaxed text-[#44403c]">{a.answer}</div>
                        {(a.citations || []).length > 0 && (
                          <div className="mt-1.5 text-[11px] text-[#78716c]">依据：{a.citations.slice(0, 2).join(' ｜ ')}</div>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </>
          )}

          {/* 随堂测实时投票卡（修复：教师可选任意正确选项 A/B/C/D） */}
          {quiz && (
            <div className="rounded-2xl border border-[#e6e3db] bg-white p-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="rounded-full bg-[#fdf1ec] px-2.5 py-0.5 text-xs font-bold text-[#b84221]">
                  随堂测验 {quiz.open ? '· 答题中' : '· 已公布答案'}
                </span>
                {role === 'teacher' && quiz.open && (
                  <div className="flex items-center gap-2">
                    <span className="text-[11px] text-[#64635e]">正确答案：</span>
                    <div className="flex gap-1">
                      {(quiz.options || []).map((_: any, i: number) => (
                        <button
                          key={i}
                          type="button"
                          onClick={() => setQuizCorrectPick(i)}
                          className={`h-6 w-6 rounded-md text-xs font-bold ${
                            quizCorrectPick === i ? 'bg-[#0d9488] text-white' : 'bg-[#f6f5f0] text-[#57534e]'
                          }`}
                        >
                          {String.fromCharCode(65 + i)}
                        </button>
                      ))}
                    </div>
                    <button
                      type="button"
                      onClick={() => sendWs({ type: 'close_quiz', correct: quizCorrectPick })}
                      className="rounded-lg bg-[#121316] px-3 py-1 text-xs font-bold text-white hover:bg-[#d4522e]"
                    >
                      公布答案
                    </button>
                  </div>
                )}
              </div>
              <h4 className="mt-2.5 text-base font-extrabold text-[#18181b]">{quiz.question}</h4>
              <div className="mt-3 space-y-2">
                {(quiz.options || []).map((opt: string, idx: number) => {
                  const totalVotes = (quiz.counts || []).reduce((a: number, b: number) => a + b, 0);
                  const cnt = (quiz.counts || [])[idx] || 0;
                  const pct = totalVotes ? Math.round((100 * cnt) / totalVotes) : 0;
                  return (
                    <button
                      key={idx}
                      type="button"
                      disabled={role === 'teacher' || !quiz.open}
                      onClick={() => sendWs({ type: 'vote', index: idx })}
                      className={`relative w-full overflow-hidden rounded-xl border px-4 py-2.5 text-left text-xs font-bold transition ${
                        quiz.correct === idx ? 'border-[#0d9488] bg-[#f0fdfa] text-[#115e59]' : 'border-[#e6e3db] bg-[#faf9f6] hover:border-[#d4522e]'
                      }`}
                    >
                      <div className="absolute inset-y-0 left-0 bg-[#fdf1ec] transition-all" style={{ width: `${pct}%` }} />
                      <div className="relative flex items-center justify-between">
                        <span>{String.fromCharCode(65 + idx)}. {opt}</span>
                        <span className="font-mono text-[#64635e]">{cnt} 票 ({pct}%)</span>
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {/* 老师端教学控场台 */}
          {role === 'teacher' && !focusMode && (
            <section className="rounded-2xl border border-[#e6e3db] bg-white p-5">
              <div className="mb-4 flex flex-wrap gap-1 border-b border-[#efede6]">
                {([
                  ['tasks', `语音捕获待办 (${pendingTasks.length})`, ListChecks],
                  ['checkin', `签到管理 (${attendance?.checked || 0}/${attendance?.total || 0})`, CheckCircle2],
                  ['quiz', '发起随堂测', MessageSquare],
                  ['announce', '发送公告', Bell],
                ] as const).map(([k, lbl, Icon]) => (
                  <button
                    key={k}
                    type="button"
                    onClick={() => setConsoleTab(k)}
                    className={`inline-flex items-center gap-1.5 border-b-2 px-3.5 py-2 text-xs font-bold transition ${
                      consoleTab === k ? 'border-[#d4522e] text-[#d4522e]' : 'border-transparent text-[#64635e] hover:text-[#18181b]'
                    }`}
                  >
                    <Icon className="h-3.5 w-3.5" /> {lbl}
                  </button>
                ))}
              </div>

              {consoleTab === 'tasks' && (
                <div className="space-y-3">
                  <p className="text-xs text-[#64635e]">
                    课堂讲到<b>点名 / 随堂练习 / 课后作业</b>时系统自动捕获并润色；<b>只有经你手动点击发布，学生才会收到</b>。
                  </p>
                  <div className="space-y-2.5">
                    {tasks.filter((t) => t.status !== 'ignored').map((t) => (
                      <div key={t.id} className={`flex flex-wrap items-start justify-between gap-3 rounded-xl border p-3.5 ${
                        t.status === 'pending' ? 'border-[#fde68a] bg-[#fffbeb]' : 'border-[#99f6e4] bg-[#f0fdfa]'
                      }`}>
                        <div className="min-w-48 flex-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className={`rounded-md px-2 py-0.5 text-[11px] font-bold ${
                              t.kind === 'homework' ? 'bg-[#fdf1ec] text-[#b84221]' : t.kind === 'quiz' ? 'bg-[#fffbeb] text-[#b45309]' : 'bg-[#f0f9ff] text-[#0284c7]'
                            }`}>{t.kind === 'homework' ? '课后作业' : t.kind === 'quiz' ? '随堂练习' : '课堂点名'}</span>
                            <span className="text-sm font-bold text-[#18181b]">{t.title}</span>
                            {t.due_text && <span className="rounded-full bg-white px-2 py-0.5 text-[11px] font-bold text-[#b45309]">截止：{t.due_text}</span>}
                            <span className="text-[11px] text-[#78716c]">引擎：{t.polish_engine}</span>
                          </div>
                          <p className="mt-1.5 text-xs text-[#44403c]">{t.polished_text || t.raw_text}</p>
                        </div>
                        {t.status === 'pending' ? (
                          <div className="flex items-center gap-1.5">
                            <button
                              type="button"
                              onClick={() => { setPubModal(t); setPubTitle(t.title || ''); setPubText(t.polished_text || t.raw_text || ''); setPubDue(t.due_text || ''); }}
                              className="rounded-xl bg-[#d4522e] px-3.5 py-1.5 text-xs font-bold text-white hover:bg-[#b84221]"
                            >
                              核对并发布
                            </button>
                            <button type="button" onClick={() => ignoreTask(t.id)} className="rounded-xl border border-[#e6e3db] bg-white px-3 py-1.5 text-xs font-semibold text-[#78716c]">忽略</button>
                          </div>
                        ) : (
                          <span className="inline-flex items-center gap-1 rounded-full bg-white px-2.5 py-1 text-[11px] font-bold text-[#0d9488]">
                            <Check className="h-3 w-3" /> 已发布给全班
                          </span>
                        )}
                      </div>
                    ))}
                    {tasks.filter((t) => t.status !== 'ignored').length === 0 && (
                      <p className="py-6 text-center text-xs text-[#a8a29e]">暂无自动捕获记录，上课口述作业/随堂练习/点名将自动出现在此。</p>
                    )}
                  </div>
                  <div className="flex gap-2 border-t border-[#efede6] pt-3">
                    <input
                      value={manualTask}
                      onChange={(e) => setManualTask(e.target.value)}
                      onKeyDown={(e) => { if (e.key === 'Enter' && manualTask.trim()) { sendWs({ type: 'compose_task', text: manualTask.trim() }); setManualTask(''); } }}
                      placeholder="也可手动录入一条，如：今天的课后作业是完成第5章习题3，下周五交"
                      className="flex-1 rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-xs outline-none focus:border-[#d4522e] focus:bg-white"
                    />
                    <button
                      type="button"
                      onClick={() => { if (manualTask.trim()) { sendWs({ type: 'compose_task', text: manualTask.trim() }); setManualTask(''); } }}
                      className="rounded-xl bg-[#121316] px-4 py-2 text-xs font-bold text-white hover:bg-[#d4522e]"
                    >
                      AI 识别润色
                    </button>
                  </div>
                </div>
              )}

              {consoleTab === 'checkin' && (
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="text-xs text-[#57534e]">
                      实到 <b className="font-mono text-[#0d9488]">{attendance?.checked || 0}</b> / {attendance?.total || 0} 人（出勤率 <b className="font-mono">{attendance?.rate || 0}%</b>）
                    </div>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        onClick={() => sendWs({ type: 'toggle_checkin', open: !attendance?.open })}
                        className={`rounded-xl px-3.5 py-1.5 text-xs font-bold text-white ${attendance?.open ? 'bg-[#d97706]' : 'bg-[#d4522e]'}`}
                      >
                        {attendance?.open ? '关闭签到' : '开放全班签到'}
                      </button>
                      <a href={`/api/sessions/${code}/attendance.csv?token=${encodeURIComponent(getToken())}`} className="rounded-xl border border-[#e6e3db] bg-white px-3 py-1.5 text-xs font-semibold text-[#57534e]">
                        导出考勤 CSV
                      </a>
                    </div>
                  </div>
                  <div className="h-2 w-full overflow-hidden rounded-full bg-[#efede6]">
                    <div className="h-full rounded-full bg-[#0d9488] transition-all" style={{ width: `${attendance?.rate || 0}%` }} />
                  </div>
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    {(attendance?.records || []).map((r: any) => (
                      <div key={r.student_id} className="flex items-center justify-between rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-xs">
                        <span className="font-bold text-[#18181b]">{r.student_name}</span>
                        <div className="flex items-center gap-1.5">
                          <span className={`rounded-full px-2 py-0.5 text-[11px] font-bold ${
                            r.status === 'present' ? 'bg-[#ecfdf5] text-[#0d9488]' : r.status === 'leave' ? 'bg-[#fffbeb] text-[#b45309]' : 'bg-[#efede6] text-[#78716c]'
                          }`}>
                            {r.status === 'present' ? '已到' : r.status === 'late' ? '迟到' : r.status === 'leave' ? '请假' : '未签'}
                          </span>
                          {r.status !== 'present' && (
                            <button type="button" onClick={() => sendWs({ type: 'mark_attendance', student_id: r.student_id, status: 'present' })} className="text-[11px] font-bold text-[#d4522e] hover:underline">
                              补签
                            </button>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {consoleTab === 'quiz' && (
                <div className="space-y-2.5">
                  <input value={quizForm.q} onChange={(e) => setQuizForm({ ...quizForm, q: e.target.value })} placeholder="随堂单选题题干" className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-xs" />
                  <div className="grid grid-cols-2 gap-2">
                    <input value={quizForm.a} onChange={(e) => setQuizForm({ ...quizForm, a: e.target.value })} placeholder="选项 A" className="rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-xs" />
                    <input value={quizForm.b} onChange={(e) => setQuizForm({ ...quizForm, b: e.target.value })} placeholder="选项 B" className="rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-xs" />
                    <input value={quizForm.c} onChange={(e) => setQuizForm({ ...quizForm, c: e.target.value })} placeholder="选项 C（可选）" className="rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-xs" />
                    <input value={quizForm.d} onChange={(e) => setQuizForm({ ...quizForm, d: e.target.value })} placeholder="选项 D（可选）" className="rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-xs" />
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      const opts = [quizForm.a, quizForm.b, quizForm.c, quizForm.d].filter((x) => x.trim());
                      if (!quizForm.q.trim() || opts.length < 2) return flash('请填写题干与至少 2 个选项');
                      sendWs({ type: 'start_quiz', question: quizForm.q.trim(), options: opts });
                      setQuizForm({ q: '', a: '', b: '', c: '', d: '' });
                    }}
                    className="rounded-xl bg-[#d4522e] px-4 py-2 text-xs font-bold text-white hover:bg-[#b84221]"
                  >
                    推送随堂测至全班
                  </button>
                </div>
              )}

              {consoleTab === 'announce' && (
                <div className="flex gap-2">
                  <input
                    value={announceText}
                    onChange={(e) => setAnnounceText(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter' && announceText.trim()) { sendWs({ type: 'announce', text: announceText.trim() }); setAnnounceText(''); } }}
                    placeholder="输入一句班级公告，学生屏幕顶部即时弹出…"
                    className="flex-1 rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-xs"
                  />
                  <button
                    type="button"
                    onClick={() => { if (announceText.trim()) { sendWs({ type: 'announce', text: announceText.trim() }); setAnnounceText(''); } }}
                    className="rounded-xl bg-[#d4522e] px-4 py-2 text-xs font-bold text-white hover:bg-[#b84221]"
                  >
                    推送全班
                  </button>
                </div>
              )}
            </section>
          )}
        </div>

        {/* 右侧课堂态势栏 */}
        {!focusMode && (
          <aside className="space-y-4 lg:col-span-4">
            <div className="rounded-2xl border border-[#e6e3db] bg-white p-4">
              <div className="mb-3 flex items-center justify-between">
                <h4 className="inline-flex items-center gap-1.5 text-sm font-bold text-[#18181b]">
                  <Users className="h-4 w-4 text-[#d4522e]" /> 在线同学 ({onlineStudents.length})
                </h4>
                <span className="font-mono text-[11px] text-[#78716c]">实到 {attendance?.checked || 0}/{attendance?.total || 0}</span>
              </div>
              <div className="max-h-52 space-y-1.5 overflow-y-auto">
                {onlineStudents.map((s) => (
                  <div key={s.id} className={`flex items-center justify-between rounded-xl px-3 py-2 text-xs ${s.hand ? 'border border-[#fde68a] bg-[#fffbeb]' : 'bg-[#faf9f6]'}`}>
                    <span className="font-bold text-[#18181b]">{s.name} {s.hand ? '✋' : ''}</span>
                    {role === 'teacher' && (
                      <button
                        type="button"
                        onClick={() => sendWs({ type: 'invite_student', student_id: s.id, on: !s.invited })}
                        className={`rounded-lg px-2.5 py-0.5 text-[11px] font-bold ${
                          s.invited ? 'bg-[#0d9488] text-white' : 'border border-[#e6e3db] bg-white text-[#d4522e]'
                        }`}
                      >
                        {s.invited ? '发言中 · 结束' : '点名发言'}
                      </button>
                    )}
                  </div>
                ))}
                {onlineStudents.length === 0 && <p className="py-4 text-center text-xs text-[#a8a29e]">等待同学进入教室…</p>}
              </div>
            </div>

            <div className="rounded-2xl border border-[#e6e3db] bg-white p-4">
              <h4 className="mb-3 text-sm font-bold text-[#18181b]">课堂理解度实时反馈</h4>
              <div className="grid grid-cols-3 gap-2 text-center">
                <div className="rounded-xl bg-[#f0fdfa] p-2.5">
                  <div className="font-mono text-lg font-extrabold text-[#0d9488]">{feedback.understood}</div>
                  <div className="text-[11px] font-semibold text-[#0f766e]">懂了</div>
                </div>
                <div className="rounded-xl bg-[#fef2f2] p-2.5">
                  <div className="font-mono text-lg font-extrabold text-[#dc2626]">{feedback.confused}</div>
                  <div className="text-[11px] font-semibold text-[#b91c1c]">没听懂</div>
                </div>
                <div className="rounded-xl bg-[#fdf1ec] p-2.5">
                  <div className="font-mono text-lg font-extrabold text-[#d4522e]">{feedback.repeat}</div>
                  <div className="text-[11px] font-semibold text-[#b84221]">再说一遍</div>
                </div>
              </div>
            </div>

            <div className="rounded-2xl border border-[#e6e3db] bg-white p-4">
              <h4 className="mb-3 text-sm font-bold text-[#18181b]">本课已发布任务</h4>
              <div className="space-y-2">
                {tasks.filter((t) => t.status === 'published').map((t) => (
                  <div key={t.id} className="rounded-xl border border-[#e6e3db] bg-[#faf9f6] p-3 text-xs">
                    <div className="font-bold text-[#18181b]">{t.title}</div>
                    <p className="mt-1 text-[#57534e]">{t.polished_text || t.raw_text}</p>
                    {t.due_text && <span className="mt-1 inline-block font-bold text-[#b45309]">截止：{t.due_text}</span>}
                  </div>
                ))}
                {tasks.filter((t) => t.status === 'published').length === 0 && (
                  <p className="py-4 text-center text-xs text-[#a8a29e]">老师确认发布作业后将实时显示在这里</p>
                )}
              </div>
            </div>
          </aside>
        )}
      </div>

      {/* 教师核对发布任务弹窗 */}
      <Modal
        open={!!pubModal}
        onClose={() => setPubModal(null)}
        title="设置并发布课堂任务"
        subtitle="请核对语音识别与模型润色后的内容，确认后将推送给全班并写入班级任务表。"
        maxWidth="max-w-md"
        footer={
          <>
            <button type="button" onClick={() => setPubModal(null)} className="rounded-xl px-4 py-2 text-xs font-semibold text-[#78716c]">取消</button>
            <button type="button" onClick={confirmPublishTask} className="rounded-xl bg-[#d4522e] px-5 py-2 text-xs font-bold text-white hover:bg-[#b84221]">确认发布给全班</button>
          </>
        }
      >
        <div className="space-y-3">
          <div>
            <label className="mb-1 block text-xs font-bold text-[#57534e]">任务标题</label>
            <input value={pubTitle} onChange={(e) => setPubTitle(e.target.value)} className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm" />
          </div>
          <div>
            <label className="mb-1 block text-xs font-bold text-[#57534e]">正文内容</label>
            <textarea value={pubText} onChange={(e) => setPubText(e.target.value)} rows={4} className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm" />
          </div>
          <div>
            <label className="mb-1 block text-xs font-bold text-[#57534e]">截止时间说明</label>
            <input value={pubDue} onChange={(e) => setPubDue(e.target.value)} placeholder="例如：下周一上课前 / 周五 23:59" className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm" />
          </div>
        </div>
      </Modal>

      {/* 结束上课确认弹窗 */}
      <ConfirmDialog
        open={confirmEnd}
        danger
        title="结束本节课程"
        description="确认结束本节课吗？结束将关闭麦克风并立即触发后台知识库对齐，自动生成会议级重点摘要与交互式思维导图。"
        confirmLabel="结束并生成摘要导图"
        onConfirm={confirmStopLecture}
        onCancel={() => setConfirmEnd(false)}
      />

      {toast && (
        <div className="fixed bottom-6 left-1/2 z-50 -translate-x-1/2 rounded-full bg-[#121316] px-5 py-2.5 text-xs font-bold text-white shadow-xl">
          {toast}
        </div>
      )}
    </AppShell>
  );
}
