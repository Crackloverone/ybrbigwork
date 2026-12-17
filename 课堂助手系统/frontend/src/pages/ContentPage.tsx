import { useEffect, useRef, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import {
  ArrowLeft, FileText, Headphones, Brain, Sparkles, Download, Play, Pause,
  Search, Edit3, CheckCircle2, BookOpen, Users, ClipboardList, Loader2, Check, X,
  Lightbulb, Target
} from 'lucide-react';
import { AppShell } from '../components/AppShell';
import { MarkmapViewer } from '../components/MarkmapViewer';
import { Modal } from '../components/Modal';
import { api, fmtClock, getToken, getUser } from '../lib/api';

type ContentTab = 'summary' | 'full' | 'mindmap';

export function ContentPage() {
  const { code = '' } = useParams();
  const [params, setParams] = useSearchParams();
  const nav = useNavigate();
  const user = getUser();

  const initTab = (params.get('tab') as ContentTab) || 'summary';
  const [tab, setTab] = useState<ContentTab>(initTab);
  const [data, setData] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [regenLoading, setRegenLoading] = useState(false);
  const [toast, setToast] = useState('');

  // 全记录搜索 + 内联纠错 + 音频播放器状态
  const audioRef = useRef<HTMLAudioElement>(null);
  const pendingSeekRef = useRef<number | null>(null);
  const [searchQ, setSearchQ] = useState('');
  const [onlyKey, setOnlyKey] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [curTime, setCurTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [speed, setSpeed] = useState(1);
  const [autoFollow, setAutoFollow] = useState(true);
  const [activeId, setActiveId] = useState('');
  const [editingItemId, setEditingItemId] = useState('');
  const [editingText, setEditingText] = useState('');

  // 教师编辑摘要 / 发布捕获任务弹窗
  const [editSummaryOpen, setEditSummaryOpen] = useState(false);
  const [summaryDraft, setSummaryDraft] = useState('');
  const [pubTask, setPubTask] = useState<any>(null);
  const [pubTitle, setPubTitle] = useState('');
  const [pubText, setPubText] = useState('');
  const [pubDue, setPubDue] = useState('');

  const flash = (m: string) => { setToast(m); window.setTimeout(() => setToast(''), 2800); };

  const load = async () => {
    setLoading(true);
    try {
      const res = await api(`/api/sessions/${encodeURIComponent(code)}/content`);
      setData(res);
      if (res.audio?.seconds) setDuration(res.audio.seconds);
    } catch (e: any) {
      flash(e.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!user) { nav('/login'); return; }
    load();
  }, [code]);

  useEffect(() => {
    const t = params.get('tab') as ContentTab | null;
    if (t && ['summary', 'full', 'mindmap'].includes(t) && t !== tab) setTab(t);
  }, [params]);

  const switchTab = (next: ContentTab) => {
    setTab(next);
    setParams({ tab: next }, { replace: true });
  };

  const session = data?.session;
  const summary = data?.summary || {};
  const transcript: any[] = data?.transcript || [];
  const mindmap = data?.mindmap || {};
  const audioMeta = data?.audio || {};
  const isTeacher = !!session?.is_teacher;

  const togglePlay = () => {
    const a = audioRef.current;
    if (!a || !audioMeta.exists) return;
    a.playbackRate = speed;
    if (a.paused) a.play().catch((e) => flash('播放失败：' + e.message));
    else a.pause();
  };

  const seekAndPlay = (t0: number, itemId?: string) => {
    switchTab('full');
    if (itemId) setActiveId(itemId);
    window.setTimeout(() => {
      if (itemId) {
        document.getElementById(`tl-${itemId}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
      const a = audioRef.current;
      if (a && audioMeta.exists) {
        a.playbackRate = speed;
        const target = Math.max(0, t0);
        if (a.readyState >= 1) {
          try { a.currentTime = target; } catch {}
          a.play().catch(() => {});
        } else {
          pendingSeekRef.current = target;
          a.load();
          a.play().catch(() => {});
        }
      } else if (!audioMeta.exists) {
        flash('已定位至对应时间轴原句（本课未录制音频）');
      }
    }, 80);
  };

  const jumpByTimeStr = (timeStr: string) => {
    const hit = transcript.find((it) => it.time === timeStr);
    if (hit) seekAndPlay(hit.t0, hit.id);
    else {
      const [m, s] = timeStr.split(':').map(Number);
      seekAndPlay((m || 0) * 60 + (s || 0));
    }
  };

  const onTimeUpdate = () => {
    const a = audioRef.current;
    if (!a) return;
    const cur = a.currentTime || 0;
    setCurTime(cur);
    const hit = transcript.find((it) => cur >= it.t0 - 0.3 && cur <= (it.t1 || it.t0 + 4) + 0.6);
    if (hit && hit.id !== activeId) {
      setActiveId(hit.id);
      if (autoFollow) {
        document.getElementById(`tl-${hit.id}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
    }
  };

  const handleRegenerate = async () => {
    setRegenLoading(true);
    try {
      await api(`/api/sessions/${code}/synthesize`, { method: 'POST' });
      flash('已结合课程知识库与大模型重新生成重点摘要与思维导图！');
      await load();
    } catch (e: any) {
      flash(e.message);
    } finally {
      setRegenLoading(false);
    }
  };

  const handleSaveSummary = async () => {
    try {
      await api(`/api/sessions/${code}/summary/edit`, { method: 'POST', json: { summary: summaryDraft } });
      setEditSummaryOpen(false);
      flash('摘要已保存并同步给全班');
      await load();
    } catch (e: any) {
      flash(e.message);
    }
  };

  const saveInlineCorrection = async (itemId: string) => {
    if (!editingText.trim()) return;
    try {
      const res = await api(`/api/sessions/${code}/items/${itemId}/correct`, {
        method: 'POST',
        json: { text: editingText.trim() },
      });
      setEditingItemId('');
      flash(res.learned ? `已更正，并自动沉淀课程热词「${res.learned}」` : '已更正该句');
      load();
    } catch (e: any) {
      flash(e.message);
    }
  };

  const handlePublishTask = async () => {
    if (!pubTask) return;
    try {
      await api(`/api/sessions/${code}/tasks/${pubTask.id}/publish`, {
        method: 'POST',
        json: { title: pubTitle.trim(), text: pubText.trim(), due: pubDue.trim() },
      });
      setPubTask(null);
      flash('已发布给全班学生，并同步至班级任务列表！');
      load();
    } catch (e: any) {
      flash(e.message);
    }
  };

  const filteredTranscript = transcript.filter((it) => {
    if (onlyKey && it.importance < 2) return false;
    if (searchQ.trim()) {
      const q = searchQ.trim().toLowerCase();
      return (it.text || '').toLowerCase().includes(q) || (it.bullet || '').toLowerCase().includes(q);
    }
    return true;
  });

  const events = summary.events || {};
  const att = events.attendance || {};

  return (
    <AppShell
      title={session?.title || '上课内容归档'}
      subtitle={session ? `${session.class_name} · ${session.course_name} · 课程码 ${code} · 全记录 ${transcript.length} 句` : '加载中…'}
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => nav(session?.class_id ? `/classes/${session.class_id}?tab=history` : '/portal')}
            className="inline-flex items-center gap-1 rounded-xl border border-[#e6e3db] bg-white px-3 py-2 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]"
          >
            <ArrowLeft className="h-3.5 w-3.5" /> 班级
          </button>
          {session?.status !== 'ended' && (
            <button type="button" onClick={() => nav(`/classroom/${code}`)} className="rounded-xl bg-[#121316] px-3 py-2 text-xs font-bold text-white hover:bg-[#d4522e]">
              回实时教室
            </button>
          )}
          <a href={`/api/sessions/${code}/export?fmt=md&token=${encodeURIComponent(getToken())}`} className="hidden items-center gap-1 rounded-xl border border-[#e6e3db] bg-white px-3 py-2 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] sm:inline-flex">
            <Download className="h-3.5 w-3.5" /> MD
          </a>
          {isTeacher && (
            <button
              type="button"
              onClick={handleRegenerate}
              disabled={regenLoading}
              className="inline-flex items-center gap-1.5 rounded-xl bg-[#d4522e] px-3.5 py-2 text-xs font-bold text-white hover:bg-[#b84221] disabled:opacity-50"
            >
              {regenLoading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
              AI 重算
            </button>
          )}
        </div>
      }
    >
      {/* 元信息 + 三大子模块分段栏 */}
      <div className="mb-6 rounded-2xl border border-[#e6e3db] bg-white">
        <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
          <div className="flex flex-wrap items-center gap-2">
            <span className={`rounded-full px-2.5 py-0.5 text-xs font-bold ${
              summary.source === 'model' || summary.source === 'teacher' ? 'bg-[#ecfdf5] text-[#0d9488]' : 'bg-[#fffbeb] text-[#b45309]'
            }`}>
              {summary.source === 'teacher' ? '教师修订版' : summary.source === 'model' ? `AI 深度重构 (${summary.engine})` : '本地规则兜底（未连模型）'}
            </span>
            <span className={`rounded-full px-2.5 py-0.5 text-xs font-bold ${
              summary.kb_mode === 'matched' ? 'bg-[#fdf1ec] text-[#b84221]' : 'bg-[#f6f5f0] text-[#57534e]'
            }`}>
              {summary.kb_mode === 'matched' ? `知识库命中 ${summary.kb_refs?.length || 0} 处` : '基于上课全文加工'}
            </span>
            {(summary.keywords || []).slice(0, 6).map((k: string) => (
              <span key={k} className="rounded-md bg-[#faf9f6] px-2 py-0.5 text-[11px] font-semibold text-[#57534e]">#{k}</span>
            ))}
          </div>
          {isTeacher && (
            <button
              type="button"
              onClick={() => { setSummaryDraft(summary.summary || ''); setEditSummaryOpen(true); }}
              className="inline-flex items-center gap-1 text-xs font-bold text-[#d4522e] hover:underline"
            >
              <Edit3 className="h-3.5 w-3.5" /> 编辑摘要
            </button>
          )}
        </div>

        <div className="flex flex-wrap gap-1 border-t border-[#efede6] px-4 pt-2">
          {([
            ['summary', '01 · 重点摘要（会议级纪要）', FileText],
            ['full', `02 · 课程全记录与原声回听 (${transcript.length})`, Headphones],
            ['mindmap', '03 · 课后交互式思维导图', Brain],
          ] as const).map(([key, label, Icon]) => (
            <button
              key={key}
              type="button"
              onClick={() => switchTab(key)}
              className={`inline-flex items-center gap-1.5 border-b-2 px-4 py-2.5 text-xs font-bold transition ${
                tab === key ? 'border-[#d4522e] text-[#d4522e]' : 'border-transparent text-[#64635e] hover:text-[#18181b]'
              }`}
            >
              <Icon className="h-4 w-4" /> {label}
            </button>
          ))}
        </div>
      </div>

      {/* 共享隐藏 Audio 元素 */}
      {audioMeta.exists && (
        <audio
          ref={audioRef}
          src={`/api/sessions/${code}/audio`}
          preload="metadata"
          onPlay={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
          onEnded={() => setPlaying(false)}
          onLoadedMetadata={() => {
            const a = audioRef.current;
            if (!a) return;
            if (a.duration && isFinite(a.duration)) setDuration(a.duration);
            if (pendingSeekRef.current != null) {
              try { a.currentTime = pendingSeekRef.current; } catch {}
              pendingSeekRef.current = null;
            }
          }}
          onTimeUpdate={onTimeUpdate}
        />
      )}

      {loading ? (
        <div className="h-64 animate-pulse rounded-2xl border border-[#e6e3db] bg-white" />
      ) : (
        <div className="pb-20">
          {/* ================= 子模块 1：重点摘要 ================= */}
          {tab === 'summary' && (
            <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
              <div className="space-y-5 lg:col-span-7">
                <div className="rounded-2xl border border-[#e6e3db] bg-white p-6">
                  <div className="flex items-center justify-between gap-2">
                    <div>
                      <div className="text-[11px] font-bold tracking-wider text-[#d4522e] uppercase">AI Distilled Summary</div>
                      <h3 className="mt-1 text-base font-extrabold text-[#18181b]">课程核心总览</h3>
                    </div>
                    {summary.source === 'model' && (
                      <span className="rounded-full bg-[#ecfdf5] px-2.5 py-1 text-[11px] font-bold text-[#0d9488]">
                        已去口语化 · 逻辑重构
                      </span>
                    )}
                  </div>
                  <p className="mt-3 rounded-xl border border-[#efede6] bg-[#faf9f6] p-4 text-sm leading-7 text-[#27272a]">
                    {summary.summary || '暂无摘要，点击右上角「AI 重算」。'}
                  </p>
                </div>

                {/* 核心概念与知识精讲（大模型提炼） */}
                {(summary.key_concepts || []).length > 0 && (
                  <div className="rounded-2xl border border-[#e6e3db] bg-white p-6">
                    <div className="mb-4 flex items-center gap-2">
                      <Lightbulb className="h-4 w-4 text-[#d4522e]" />
                      <h3 className="text-base font-extrabold text-[#18181b]">核心概念与原理精讲</h3>
                    </div>
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                      {summary.key_concepts.map((kc: any, idx: number) => (
                        <div key={idx} className="rounded-xl border border-[#e6e3db] bg-[#faf9f6] p-4">
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-sm font-extrabold text-[#18181b]">{kc.term}</span>
                            {kc.time && (
                              <button
                                type="button"
                                onClick={() => seekAndPlay(kc.t0 || 0, kc.item_id)}
                                className="inline-flex items-center gap-1 rounded-md border border-[#e6e3db] bg-white px-1.5 py-0.5 font-mono text-[10px] font-bold text-[#d4522e] hover:border-[#d4522e]"
                                title="溯源回听老师原话"
                              >
                                <Play className="h-2.5 w-2.5" /> {kc.time}
                              </button>
                            )}
                          </div>
                          <p className="mt-2 text-xs leading-relaxed text-[#57534e]">{kc.explanation}</p>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                <div className="rounded-2xl border border-[#e6e3db] bg-white p-6">
                  <div className="mb-4">
                    <h3 className="text-base font-extrabold text-[#18181b]">知识逻辑模块精要</h3>
                    <p className="text-xs text-[#78716c]">经大模型打破口语顺序、按知识结构重组润色；点击时间戳可随时溯源回听原声。</p>
                  </div>
                  <div className="space-y-3.5">
                    {(summary.chapters || []).map((ch: any, idx: number) => (
                      <div key={idx} className="rounded-xl border border-[#e6e3db] bg-[#faf9f6] p-4">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="flex h-6 w-6 items-center justify-center rounded-lg bg-[#121316] font-mono text-[11px] font-bold text-white">0{idx + 1}</span>
                          <h4 className="text-sm font-extrabold text-[#18181b]">{ch.title}</h4>
                          {ch.start_time && (
                            <button
                              type="button"
                              onClick={() => seekAndPlay(ch.t0 || 0)}
                              className="ml-auto inline-flex items-center gap-1 rounded-full border border-[#f4cabd] bg-[#fdf1ec] px-2.5 py-0.5 font-mono text-[11px] font-bold text-[#b84221] hover:bg-[#fae2d7]"
                            >
                              <Play className="h-3 w-3" /> {ch.start_time}{ch.end_time && ch.end_time !== ch.start_time ? ` - ${ch.end_time}` : ''}
                            </button>
                          )}
                        </div>
                        {ch.summary && <p className="mt-2 pl-8 text-xs leading-relaxed text-[#57534e]">{ch.summary}</p>}
                        <ul className="mt-3 space-y-2 pl-8">
                          {(ch.bullets || []).map((b: any, bi: number) => (
                            <li key={bi} className="flex items-start gap-2 text-xs text-[#18181b]">
                              <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-[#d4522e]" />
                              <span className="flex-1 leading-relaxed">{b.text}</span>
                              {b.time && (
                                <button
                                  type="button"
                                  onClick={() => seekAndPlay(b.t0 || 0, b.item_id)}
                                  className="shrink-0 rounded border border-[#e6e3db] bg-white px-1.5 py-0.5 font-mono text-[10px] font-bold text-[#78716c] hover:border-[#d4522e] hover:text-[#d4522e]"
                                  title="回听对应原声片段"
                                >
                                  {b.time}
                                </button>
                              )}
                            </li>
                          ))}
                        </ul>
                      </div>
                    ))}
                    {(summary.chapters || []).length === 0 && <p className="py-6 text-center text-xs text-[#a8a29e]">暂无知识模块</p>}
                  </div>
                </div>

                {/* 重难点、考点与复习建议（大模型归纳） */}
                {((summary.exam_tips || []).length > 0 || summary.study_advice) && (
                  <div className="rounded-2xl border border-[#f4cabd] bg-[#fdf1ec]/65 p-6">
                    <div className="mb-3 flex items-center gap-2">
                      <Target className="h-4 w-4 text-[#d4522e]" />
                      <h3 className="text-base font-extrabold text-[#18181b]">重难点考点与课后复习建议</h3>
                    </div>
                    {(summary.exam_tips || []).length > 0 && (
                      <ul className="space-y-2">
                        {summary.exam_tips.map((tip: string, i: number) => (
                          <li key={i} className="flex items-start gap-2 rounded-xl bg-white/90 px-3.5 py-2.5 text-xs leading-relaxed text-[#27272a]">
                            <span className="mt-0.5 shrink-0 rounded bg-[#d4522e] px-1.5 py-0.5 font-mono text-[10px] font-bold text-white">重点</span>
                            <span>{tip}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                    {summary.study_advice && (
                      <p className="mt-3 rounded-xl border border-[#f4cabd]/70 bg-white/75 p-3.5 text-xs leading-relaxed text-[#57534e]">
                        <b className="text-[#b84221]">复习建议：</b>{summary.study_advice}
                      </p>
                    )}
                  </div>
                )}
              </div>

              <div className="space-y-5 lg:col-span-5">
                <div className="rounded-2xl border border-[#e6e3db] bg-white p-5">
                  <div className="mb-3 flex items-center gap-2">
                    <BookOpen className="h-4 w-4 text-[#d4522e]" />
                    <h3 className="text-sm font-bold text-[#18181b]">知识库语义对齐</h3>
                  </div>
                  {(summary.kb_refs || []).length > 0 ? (
                    <div className="space-y-3">
                      {summary.kb_refs.map((r: any, idx: number) => {
                        const pct = Math.min(99, Math.max(40, Math.round((r.score || 0.6) * 100)));
                        return (
                          <div key={idx} className="rounded-xl border border-[#e6e3db] bg-[#faf9f6] p-3.5">
                            <div className="flex items-center justify-between gap-2 text-xs">
                              <span className="font-bold text-[#18181b]">《{r.title}》</span>
                              <span className="rounded-full bg-[#ecfdf5] px-2 py-0.5 font-mono text-[11px] font-bold text-[#0d9488]">
                                {r.match === 'hybrid' ? 'bge语义' : '词法'} · {pct}%
                              </span>
                            </div>
                            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-[#efede6]">
                              <div className="h-full rounded-full bg-[#0d9488]" style={{ width: `${pct}%` }} />
                            </div>
                            <p className="mt-2 line-clamp-4 text-xs leading-relaxed text-[#57534e]">{r.text}</p>
                          </div>
                        );
                      })}
                    </div>
                  ) : (
                    <p className="rounded-xl bg-[#faf9f6] p-4 text-xs text-[#64635e]">
                      本课程未上传知识库或未命中资料；当前摘要与思维导图已直接基于上课全文加工生成。
                    </p>
                  )}
                </div>

                <div className="space-y-3 rounded-2xl border border-[#e6e3db] bg-white p-5">
                  <div className="flex items-center justify-between">
                    <h3 className="inline-flex items-center gap-1.5 text-sm font-bold text-[#18181b]">
                      <Users className="h-4 w-4 text-[#0d9488]" /> 点名与出勤实况
                    </h3>
                    {att.total > 0 && <span className="rounded-full bg-[#ecfdf5] px-2.5 py-0.5 font-mono text-xs font-bold text-[#0d9488]">{att.checked}/{att.total} ({att.rate}%)</span>}
                  </div>
                  {(att.checked_names || []).length > 0 && <p className="text-xs text-[#57534e]"><b>已到：</b>{att.checked_names.join('、')}</p>}
                  {(att.absent_names || []).length > 0 && <p className="text-xs text-[#dc2626]"><b>未签：</b>{att.absent_names.join('、')}</p>}
                  {(events.callouts || []).map((c: any) => (
                    <div key={c.id} className="flex items-center justify-between rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-xs">
                      <span><b className="text-[#18181b]">课堂呼名：</b>{(c.targets || []).join('、')}</span>
                      <button type="button" onClick={() => seekAndPlay(c.anchor_t0 || 0, c.anchor_item_id)} className="font-mono font-bold text-[#d4522e] hover:underline">{c.anchor_time}</button>
                    </div>
                  ))}
                </div>

                <div className="space-y-3 rounded-2xl border border-[#e6e3db] bg-white p-5">
                  <h3 className="inline-flex items-center gap-1.5 text-sm font-bold text-[#18181b]">
                    <ClipboardList className="h-4 w-4 text-[#d4522e]" /> 语音记录的作业与随堂练
                  </h3>
                  {(events.pending_tasks || []).filter((t: any) => t.kind !== 'rollcall').map((t: any) => (
                    <div key={t.id} className="space-y-2 rounded-xl border border-[#fde68a] bg-[#fffbeb] p-3.5 text-xs">
                      <div className="flex items-center justify-between">
                        <span className="font-bold text-[#92400e]">待老师发布 · {t.title}</span>
                        {t.due && <span className="text-[11px] font-semibold text-[#b45309]">截止：{t.due}</span>}
                      </div>
                      <p className="text-[#44403c]">{t.text}</p>
                      {isTeacher && (
                        <button
                          type="button"
                          onClick={() => { setPubTask(t); setPubTitle(t.title || ''); setPubText(t.text || ''); setPubDue(t.due || ''); }}
                          className="rounded-lg bg-[#d4522e] px-3 py-1.5 text-xs font-bold text-white hover:bg-[#b84221]"
                        >
                          核对设置并发布
                        </button>
                      )}
                    </div>
                  ))}
                  {(events.published_tasks || []).filter((t: any) => t.kind !== 'rollcall').map((t: any) => (
                    <div key={t.id} className="rounded-xl border border-[#99f6e4] bg-[#f0fdfa] p-3 text-xs">
                      <div className="flex items-center gap-1.5 font-bold text-[#115e59]">
                        <CheckCircle2 className="h-3.5 w-3.5 text-[#0d9488]" /> {t.title}
                      </div>
                      <p className="mt-1 text-[#44403c]">{t.text}</p>
                    </div>
                  ))}
                  {!(events.pending_tasks || []).some((t: any) => t.kind !== 'rollcall') &&
                   !(events.published_tasks || []).some((t: any) => t.kind !== 'rollcall') && (
                    <p className="py-4 text-center text-xs text-[#a8a29e]">本课暂无捕获的作业或随堂练习</p>
                  )}
                </div>
              </div>
            </div>
          )}

          {/* ================= 子模块 2：课程全记录（含内联纠错学热词） ================= */}
          {tab === 'full' && (
            <div className="rounded-2xl border border-[#e6e3db] bg-white p-5">
              <div className="mb-4 flex flex-wrap items-center gap-3">
                <div className="relative min-w-52 flex-1">
                  <Search className="absolute left-3 top-2.5 h-4 w-4 text-[#a8a29e]" />
                  <input
                    value={searchQ}
                    onChange={(e) => setSearchQ(e.target.value)}
                    placeholder="搜索课堂全记录关键词…"
                    className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] py-2 pl-9 pr-3 text-xs outline-none focus:border-[#d4522e] focus:bg-white"
                  />
                </div>
                <label className="flex items-center gap-1.5 text-xs font-semibold text-[#57534e]">
                  <input type="checkbox" checked={onlyKey} onChange={(e) => setOnlyKey(e.target.checked)} className="accent-[#d4522e]" /> 只看重点句
                </label>
                <span className="font-mono text-xs text-[#78716c]">{filteredTranscript.length} / {transcript.length} 句</span>
              </div>

              <div className="space-y-2 border-l-2 border-[#e6e3db] pl-4">
                {filteredTranscript.map((it) => {
                  const editing = editingItemId === it.id;
                  return (
                    <div
                      key={it.id}
                      id={`tl-${it.id}`}
                      className={`rounded-xl border p-3.5 transition ${
                        activeId === it.id
                          ? 'border-[#d4522e] bg-[#fdf1ec]/65 ring-2 ring-[#d4522e]/15'
                          : it.importance >= 2
                            ? 'border-[#e6e3db] border-l-4 border-l-[#d4522e] bg-white'
                            : 'border-[#efede6] bg-[#faf9f6]/70'
                      }`}
                    >
                      <div className="flex flex-wrap items-start gap-2.5">
                        <button
                          type="button"
                          onClick={() => seekAndPlay(it.t0, it.id)}
                          className="inline-flex shrink-0 items-center gap-1 rounded-lg bg-[#121316] px-2.5 py-1 font-mono text-[11px] font-bold text-white hover:bg-[#d4522e]"
                        >
                          <Play className="h-3 w-3" /> {it.time}
                        </button>
                        <span className={`shrink-0 rounded-md px-2 py-0.5 text-[11px] font-bold ${
                          it.speaker === '生' ? 'bg-[#ecfdf5] text-[#0d9488]' : it.speaker === '他' ? 'bg-[#fffbeb] text-[#b45309]' : 'bg-[#efede6] text-[#44403c]'
                        }`}>{it.speaker}</span>

                        {editing ? (
                          <div className="flex flex-1 flex-wrap items-center gap-2">
                            <input
                              autoFocus
                              value={editingText}
                              onChange={(e) => setEditingText(e.target.value)}
                              onKeyDown={(e) => {
                                if (e.key === 'Enter') saveInlineCorrection(it.id);
                                if (e.key === 'Escape') setEditingItemId('');
                              }}
                              className="min-w-60 flex-1 rounded-lg border border-[#d4522e] bg-white px-3 py-1.5 text-sm outline-none"
                            />
                            <button type="button" onClick={() => saveInlineCorrection(it.id)} className="inline-flex items-center gap-1 rounded-lg bg-[#d4522e] px-3 py-1.5 text-xs font-bold text-white">
                              <Check className="h-3.5 w-3.5" /> 保存并学热词
                            </button>
                            <button type="button" onClick={() => setEditingItemId('')} className="rounded-lg p-1.5 text-[#78716c] hover:bg-[#efede6]">
                              <X className="h-4 w-4" />
                            </button>
                          </div>
                        ) : (
                          <>
                            <div className="flex-1 text-sm leading-relaxed text-[#18181b]">
                              <span>{it.text}</span>
                              {it.rescore === 'changed' && <span className="ml-2 rounded bg-[#ecfdf5] px-1.5 py-0.5 text-[10px] font-bold text-[#0d9488]">精校</span>}
                              {it.corrected && <span className="ml-2 rounded bg-[#fdf1ec] px-1.5 py-0.5 text-[10px] font-bold text-[#d4522e]">师已校</span>}
                              {it.kb_hit?.title && <span className="ml-2 rounded bg-[#fffbeb] px-1.5 py-0.5 text-[10px] font-semibold text-[#b45309]">《{it.kb_hit.title}》</span>}
                            </div>
                            {isTeacher && (
                              <button
                                type="button"
                                onClick={() => { setEditingItemId(it.id); setEditingText(it.text); }}
                                className="shrink-0 rounded-lg border border-[#e6e3db] bg-white px-2.5 py-1 text-[11px] font-semibold text-[#64635e] hover:border-[#d4522e] hover:text-[#d4522e]"
                              >
                                纠错学热词
                              </button>
                            )}
                          </>
                        )}
                      </div>
                    </div>
                  );
                })}
                {filteredTranscript.length === 0 && <p className="py-10 text-center text-xs text-[#a8a29e]">没有匹配的课堂记录</p>}
              </div>
            </div>
          )}

          {/* ================= 子模块 3：Markmap 思维导图 ================= */}
          {tab === 'mindmap' && (
            <div className="rounded-2xl border border-[#e6e3db] bg-white p-5">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h3 className="text-base font-extrabold text-[#18181b]">课后多层级知识思维导图</h3>
                  <p className="text-xs text-[#78716c]">
                    由 {mindmap.engine || 'local'} {mindmap.kb_mode === 'matched' ? '结合课程知识库' : '基于课堂全文'}深度抽象重构 · 支持点击溯源时间锚点回听原声
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  {mindmap.source === 'model' && (
                    <span className="rounded-full bg-[#ecfdf5] px-2.5 py-1 text-[11px] font-bold text-[#0d9488]">
                      AI 逻辑重构树
                    </span>
                  )}
                  <span className="rounded-full bg-[#fdf1ec] px-3 py-1 text-xs font-bold text-[#b84221]">
                    {(mindmap.branches || []).length} 个一级知识板块
                  </span>
                </div>
              </div>
              {mindmap.markdown ? (
                <MarkmapViewer markdown={mindmap.markdown} title={session?.title || code} onTimeClick={jumpByTimeStr} onToast={flash} />
              ) : (
                <p className="py-12 text-center text-xs text-[#a8a29e]">暂无导图数据，点击右上角「AI 重算」即可生成。</p>
              )}
            </div>
          )}
        </div>
      )}

      {/* 底部常驻黑胶风原声回听控制台 */}
      {audioMeta.exists && (
        <div className="fixed bottom-4 left-4 right-4 z-30 mx-auto max-w-4xl rounded-2xl border border-white/10 bg-[#121316]/95 px-5 py-3 text-white shadow-2xl backdrop-blur-md lg:left-72">
          <div className="flex flex-wrap items-center gap-3">
            <button
              type="button"
              onClick={togglePlay}
              className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-[#d4522e] text-white hover:bg-[#b84221]"
            >
              {playing ? <Pause className="h-4 w-4" /> : <Play className="h-4 w-4" />}
            </button>
            <span className="font-mono text-xs font-bold text-[#e7e5e4] tabular-nums">
              {fmtClock(curTime)} <span className="text-[#78716c]">/ {fmtClock(duration)}</span>
            </span>
            <input
              type="range"
              min={0}
              max={Math.max(1, duration)}
              step={0.1}
              value={curTime}
              onChange={(e) => {
                const v = Number(e.target.value);
                setCurTime(v);
                if (audioRef.current) audioRef.current.currentTime = v;
              }}
              className="flex-1 cursor-pointer accent-[#d4522e]"
            />
            <select
              value={speed}
              onChange={(e) => { const s = Number(e.target.value); setSpeed(s); if (audioRef.current) audioRef.current.playbackRate = s; }}
              className="rounded-lg border border-white/15 bg-white/10 px-2 py-1 text-xs font-bold text-white"
            >
              {[0.75, 1, 1.25, 1.5, 2].map((s) => <option key={s} value={s} className="text-black">{s}x</option>)}
            </select>
            <label className="hidden items-center gap-1.5 text-[11px] text-[#a8a29e] sm:flex">
              <input type="checkbox" checked={autoFollow} onChange={(e) => setAutoFollow(e.target.checked)} className="accent-[#14b8a6]" /> 跟随高亮
            </label>
          </div>
        </div>
      )}

      {/* 编辑摘要弹窗 */}
      <Modal
        open={editSummaryOpen}
        onClose={() => setEditSummaryOpen(false)}
        title="编辑本节重点摘要"
        footer={
          <>
            <button type="button" onClick={() => setEditSummaryOpen(false)} className="rounded-xl px-4 py-2 text-xs font-semibold text-[#78716c]">取消</button>
            <button type="button" onClick={handleSaveSummary} className="rounded-xl bg-[#d4522e] px-5 py-2 text-xs font-bold text-white hover:bg-[#b84221]">保存修订</button>
          </>
        }
      >
        <textarea value={summaryDraft} onChange={(e) => setSummaryDraft(e.target.value)} rows={6} className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] p-3.5 text-sm outline-none focus:border-[#d4522e] focus:bg-white" />
      </Modal>

      {/* 手动发布捕获任务弹窗 */}
      <Modal
        open={!!pubTask}
        onClose={() => setPubTask(null)}
        title="核对设置并发布给全班"
        maxWidth="max-w-md"
        footer={
          <>
            <button type="button" onClick={() => setPubTask(null)} className="rounded-xl px-4 py-2 text-xs font-semibold text-[#78716c]">取消</button>
            <button type="button" onClick={handlePublishTask} className="rounded-xl bg-[#d4522e] px-5 py-2 text-xs font-bold text-white hover:bg-[#b84221]">正式发布</button>
          </>
        }
      >
        <div className="space-y-3">
          <input value={pubTitle} onChange={(e) => setPubTitle(e.target.value)} placeholder="任务标题" className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm" />
          <textarea value={pubText} onChange={(e) => setPubText(e.target.value)} rows={4} className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm" />
          <input value={pubDue} onChange={(e) => setPubDue(e.target.value)} placeholder="截止时间（例如：下周一）" className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm" />
        </div>
      </Modal>

      {toast && <div className="fixed bottom-20 left-1/2 z-50 -translate-x-1/2 rounded-full bg-[#121316] px-5 py-2.5 text-xs font-bold text-white shadow-xl">{toast}</div>}
    </AppShell>
  );
}
