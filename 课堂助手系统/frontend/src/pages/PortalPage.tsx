import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Plus, Users, BookOpen, Radio, ArrowRight, KeyRound,
  AudioWaveform, Copy, CheckCircle2, RefreshCw
} from 'lucide-react';
import { AppShell } from '../components/AppShell';
import { Modal } from '../components/Modal';
import { api, getUser } from '../lib/api';

const CARD_BANDS = ['bg-[#d4522e]', 'bg-[#0d9488]', 'bg-[#d97706]', 'bg-[#3f3f46]', 'bg-[#0284c7]'];

export function PortalPage() {
  const user = getUser();
  const nav = useNavigate();

  const [classes, setClasses] = useState<any[]>([]);
  const [vp, setVp] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [showCreate, setShowCreate] = useState(false);
  const [showJoin, setShowJoin] = useState(false);
  const [name, setName] = useState('');
  const [term, setTerm] = useState('2026 秋季');
  const [joinMode, setJoinMode] = useState<'open' | 'approval'>('open');
  const [inviteCode, setInviteCode] = useState('');
  const [toast, setToast] = useState('');

  const flash = (m: string) => {
    setToast(m);
    window.setTimeout(() => setToast(''), 2800);
  };

  const load = async () => {
    setLoading(true);
    try {
      const [clsRes, vpRes] = await Promise.all([
        api('/api/classes'),
        api('/api/voiceprint/me').catch(() => null),
      ]);
      setClasses(clsRes.classes || []);
      setVp(vpRes);
    } catch (e: any) {
      flash(e.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!user) { nav('/login'); return; }
    if (user.role === 'admin') { nav('/admin'); return; }
    load();
  }, []);

  const handleCreate = async () => {
    if (!name.trim()) return flash('请输入班级名称');
    try {
      const cls = await api('/api/classes', {
        method: 'POST',
        json: { name: name.trim(), term: term.trim(), join_mode: joinMode },
      });
      setShowCreate(false);
      setName('');
      flash(`班级已创建，6 位邀请码：${cls.invite_code}`);
      load();
    } catch (e: any) {
      flash(e.message);
    }
  };

  const handleJoin = async () => {
    if (!/^\d{6}$/.test(inviteCode.trim())) return flash('请输入 6 位数字邀请码');
    try {
      const res = await api('/api/classes/join', { method: 'POST', json: { invite_code: inviteCode.trim() } });
      setShowJoin(false);
      setInviteCode('');
      flash(res.pending ? '已提交入班申请，等待老师审批' : `已加入班级「${res.name}」`);
      load();
    } catch (e: any) {
      flash(e.message);
    }
  };

  const liveClasses = classes.filter((c) => c.active_session);
  const totalCourses = classes.reduce((s, c) => s + (c.courses?.length || 0), 0);
  const totalStudents = classes.reduce((s, c) => s + (c.members?.length || 0), 0);

  return (
    <AppShell
      title={user?.role === 'teacher' ? '教师教学工作台' : '学生学习工作台'}
      subtitle={`欢迎回来，${user?.display_name || ''} · 实时字幕、课表签到与知识沉淀一站协同`}
      actions={
        <>
          <button
            type="button"
            onClick={load}
            className="inline-flex items-center gap-1.5 rounded-xl border border-[#e6e3db] bg-white px-3 py-2 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]"
          >
            <RefreshCw className="h-3.5 w-3.5" /> 刷新
          </button>
          {user?.role === 'teacher' ? (
            <button
              type="button"
              onClick={() => setShowCreate(true)}
              className="inline-flex items-center gap-1.5 rounded-xl bg-[#d4522e] px-4 py-2 text-xs font-bold text-white shadow-sm hover:bg-[#b84221]"
            >
              <Plus className="h-4 w-4" /> 创建班级
            </button>
          ) : (
            <button
              type="button"
              onClick={() => setShowJoin(true)}
              className="inline-flex items-center gap-1.5 rounded-xl bg-[#d4522e] px-4 py-2 text-xs font-bold text-white shadow-sm hover:bg-[#b84221]"
            >
              <KeyRound className="h-4 w-4" /> 输入邀请码加入
            </button>
          )}
        </>
      }
    >
      {/* 正在上课实时焦点条 */}
      {liveClasses.length > 0 && (
        <div className="mb-6 space-y-3">
          {liveClasses.map((c) => (
            <div
              key={c.id}
              className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-[#14b8a6]/35 bg-[#121316] px-6 py-4 text-white shadow-lg"
            >
              <div className="flex items-center gap-3.5">
                <span className="relative flex h-3 w-3">
                  <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-[#14b8a6] opacity-75" />
                  <span className="relative inline-flex h-3 w-3 rounded-full bg-[#14b8a6]" />
                </span>
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded-md bg-[#d4522e] px-2 py-0.5 text-[10px] font-bold">
                      {c.active_session.kind === 'exam' ? '考试进行中' : '正在上课'}
                    </span>
                    <span className="text-sm font-extrabold">{c.name} · {c.active_session.title}</span>
                    {c.active_session.checkin_open ? (
                      <span className="rounded-full bg-[#0d9488]/25 px-2.5 py-0.5 text-[11px] font-bold text-[#5eead4]">
                        签到开放中
                      </span>
                    ) : null}
                  </div>
                  <p className="mt-0.5 text-xs text-[#a8a29e]">
                    课程码 <span className="font-mono font-bold text-white">{c.active_session.code}</span> · 点击右侧立即进入实时三行字幕教室
                  </p>
                </div>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => nav(`/classroom/${c.active_session.code}`)}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-[#d4522e] px-4 py-2 text-xs font-bold text-white hover:bg-[#b84221]"
                >
                  <Radio className="h-3.5 w-3.5" />
                  {user?.role === 'student' ? (c.active_session.checkin_open ? '进课堂并签到' : '进入实时课堂') : '回到上课演播台'}
                </button>
                <button
                  type="button"
                  onClick={() => nav(`/sessions/${c.active_session.code}/content`)}
                  className="rounded-xl border border-white/15 bg-white/10 px-3.5 py-2 text-xs font-semibold text-white hover:bg-white/15"
                >
                  上课内容
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* 顶部 Bento 概览行：统计 + 声纹身份准备卡 */}
      <div className="mb-7 grid grid-cols-1 gap-4 lg:grid-cols-12">
        <div className="grid grid-cols-3 gap-3 lg:col-span-7">
          <div className="rounded-2xl border border-[#e6e3db] bg-white p-5">
            <div className="text-xs font-semibold text-[#78716c]">{user?.role === 'teacher' ? '负责班级' : '加入班级'}</div>
            <div className="mt-2 font-mono text-2xl font-extrabold text-[#18181b] tabular-nums">{classes.length}</div>
            <div className="mt-1 text-[11px] text-[#a8a29e]">{liveClasses.length} 个正在上课</div>
          </div>
          <div className="rounded-2xl border border-[#e6e3db] bg-white p-5">
            <div className="text-xs font-semibold text-[#78716c]">关联课程</div>
            <div className="mt-2 font-mono text-2xl font-extrabold text-[#18181b] tabular-nums">{totalCourses}</div>
            <div className="mt-1 text-[11px] text-[#a8a29e]">含周课表与知识库</div>
          </div>
          <div className="rounded-2xl border border-[#e6e3db] bg-white p-5">
            <div className="text-xs font-semibold text-[#78716c]">班级成员</div>
            <div className="mt-2 font-mono text-2xl font-extrabold text-[#18181b] tabular-nums">{totalStudents}</div>
            <div className="mt-1 text-[11px] text-[#a8a29e]">花名册实时同步</div>
          </div>
        </div>

        {/* 独立声纹身份状态快捷卡 */}
        <div
          onClick={() => nav('/voiceprint')}
          className={`group flex cursor-pointer items-center justify-between gap-4 rounded-2xl border p-5 transition lg:col-span-5 ${
            vp?.enrolled
              ? 'border-[#99f6e4] bg-[#f0fdfa] hover:border-[#0d9488]'
              : 'border-[#f4cabd] bg-[#fdf1ec] hover:border-[#d4522e]'
          }`}
        >
          <div className="flex items-start gap-3.5">
            <div className={`flex h-11 w-11 shrink-0 items-center justify-center rounded-xl ${
              vp?.enrolled ? 'bg-[#0d9488] text-white' : 'bg-[#d4522e] text-white'
            }`}>
              <AudioWaveform className="h-5 w-5" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <span className="text-sm font-extrabold text-[#18181b]">个人声纹身份</span>
                {vp?.enrolled ? (
                  <span className="inline-flex items-center gap-1 rounded-full bg-white px-2 py-0.5 text-[10px] font-bold text-[#0d9488]">
                    <CheckCircle2 className="h-3 w-3" /> 已绑定
                  </span>
                ) : (
                  <span className="rounded-full bg-white px-2 py-0.5 text-[10px] font-bold text-[#d4522e]">待注册</span>
                )}
              </div>
              <p className="mt-1 text-xs leading-relaxed text-[#57534e]">
                {vp?.enrolled
                  ? `已绑定至「${user?.display_name}」账号，开课自动启用主讲人声纹护航。`
                  : user?.role === 'teacher'
                    ? '建议上课前先前往声纹中心录制 6–8 秒个人声纹，实现一人一纹绑定。'
                    : '前往声纹中心绑定个人声纹，课堂发言更精准识别身份。'}
              </p>
            </div>
          </div>
          <ArrowRight className="h-4 w-4 shrink-0 text-[#78716c] transition group-hover:translate-x-1" />
        </div>
      </div>

      {/* 班级列表 */}
      <div className="mb-3 flex items-center justify-between">
        <h2 className="text-sm font-extrabold tracking-tight text-[#18181b]">
          {user?.role === 'teacher' ? '我创建的班级' : '我加入的班级'}
        </h2>
        <span className="text-xs text-[#78716c]">共 {classes.length} 个班级</span>
      </div>

      {loading ? (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
          {[1, 2, 3].map((i) => <div key={i} className="h-44 animate-pulse rounded-2xl border border-[#e6e3db] bg-white" />)}
        </div>
      ) : classes.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-[#d6d3ca] bg-white py-16 text-center">
          <Users className="mx-auto h-10 w-10 text-[#d6d3ca]" />
          <p className="mt-3 text-sm font-bold text-[#44403c]">
            {user?.role === 'teacher' ? '尚未创建班级' : '尚未加入任何班级'}
          </p>
          <p className="mt-1 text-xs text-[#78716c]">
            {user?.role === 'teacher'
              ? '点击右上角「创建班级」，生成 6 位邀请码分享给同学即可开始排课与上课。'
              : '向任课老师获取 6 位邀请码，加入班级查看周课表、签到与课后内容。'}
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
          {classes.map((c, idx) => (
            <div
              key={c.id}
              onClick={() => nav(`/classes/${c.id}`)}
              className="group relative flex cursor-pointer flex-col overflow-hidden rounded-2xl border border-[#e6e3db] bg-white transition hover:-translate-y-0.5 hover:border-[#d4522e]/60 hover:shadow-md"
            >
              <div className={`h-1.5 w-full ${CARD_BANDS[idx % CARD_BANDS.length]}`} />
              <div className="flex flex-1 flex-col p-5">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <span className="inline-block rounded-md bg-[#f6f5f0] px-2 py-0.5 text-[11px] font-semibold text-[#64635e]">
                      {c.term || '当前学期'}
                    </span>
                    <h3 className="mt-2 text-base font-extrabold text-[#18181b] group-hover:text-[#d4522e]">{c.name}</h3>
                  </div>
                  {c.active_session ? (
                    <span className="inline-flex items-center gap-1.5 rounded-full bg-[#ecfdf5] px-2.5 py-1 text-[11px] font-bold text-[#0d9488]">
                      <span className="h-1.5 w-1.5 rounded-full bg-[#0d9488]" /> 上课中
                    </span>
                  ) : user?.role === 'teacher' ? (
                    <button
                      type="button"
                      title="点击复制邀请码"
                      onClick={(e) => {
                        e.stopPropagation();
                        navigator.clipboard?.writeText(c.invite_code);
                        flash(`已复制邀请码 ${c.invite_code}`);
                      }}
                      className="inline-flex items-center gap-1 rounded-lg border border-[#e6e3db] bg-[#faf9f6] px-2.5 py-1 font-mono text-xs font-bold text-[#18181b] hover:border-[#d4522e] hover:text-[#d4522e]"
                    >
                      {c.invite_code} <Copy className="h-3 w-3 opacity-60" />
                    </button>
                  ) : null}
                </div>

                <div className="mt-4 flex items-center gap-4 text-xs text-[#64635e]">
                  <span className="inline-flex items-center gap-1.5"><Users className="h-3.5 w-3.5 text-[#a8a29e]" /> {c.members?.length || 0} 名学生</span>
                  <span className="inline-flex items-center gap-1.5"><BookOpen className="h-3.5 w-3.5 text-[#a8a29e]" /> {c.courses?.length || 0} 门课程</span>
                </div>

                <div className="mt-auto flex flex-wrap items-center gap-1.5 border-t border-[#f3f1ea] pt-3.5 mt-4">
                  {(c.courses || []).slice(0, 3).map((co: any) => (
                    <span key={co.id} className="rounded-md bg-[#faf9f6] px-2 py-0.5 text-[11px] font-medium text-[#57534e]">
                      {co.name}
                    </span>
                  ))}
                  {(c.courses || []).length === 0 && <span className="text-[11px] text-[#a8a29e]">暂未排课</span>}
                  <span className="ml-auto inline-flex items-center gap-1 text-xs font-bold text-[#d4522e]">
                    进入 <ArrowRight className="h-3.5 w-3.5 transition group-hover:translate-x-0.5" />
                  </span>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* 创建班级弹窗 */}
      <Modal
        open={showCreate}
        onClose={() => setShowCreate(false)}
        title="创建新班级"
        subtitle="创建后自动生成 6 位数字邀请码，同学输入邀请码即可加入。"
        maxWidth="max-w-md"
        footer={
          <>
            <button type="button" onClick={() => setShowCreate(false)} className="rounded-xl px-4 py-2 text-xs font-semibold text-[#78716c]">取消</button>
            <button type="button" onClick={handleCreate} className="rounded-xl bg-[#d4522e] px-5 py-2 text-xs font-bold text-white hover:bg-[#b84221]">创建班级</button>
          </>
        }
      >
        <div className="space-y-3.5">
          <div>
            <label className="mb-1 block text-xs font-bold text-[#57534e]">班级名称</label>
            <input
              autoFocus
              value={name}
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') handleCreate(); }}
              placeholder="例如：2024 级人工智能 1 班"
              className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2.5 text-sm outline-none focus:border-[#d4522e] focus:bg-white"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-bold text-[#57534e]">所属学期</label>
            <input
              value={term}
              onChange={(e) => setTerm(e.target.value)}
              placeholder="例如：2026 秋季"
              className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2.5 text-sm outline-none focus:border-[#d4522e] focus:bg-white"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-bold text-[#57534e]">入班方式</label>
            <div className="grid grid-cols-2 gap-2">
              {([['open', '输码直接加入'], ['approval', '需老师审批通过']] as const).map(([v, l]) => (
                <button
                  key={v}
                  type="button"
                  onClick={() => setJoinMode(v)}
                  className={`rounded-xl border py-2 text-xs font-bold transition ${
                    joinMode === v ? 'border-[#d4522e] bg-[#fdf1ec] text-[#b84221]' : 'border-[#e6e3db] bg-white text-[#57534e]'
                  }`}
                >
                  {l}
                </button>
              ))}
            </div>
          </div>
        </div>
      </Modal>

      {/* 加入班级弹窗 */}
      <Modal
        open={showJoin}
        onClose={() => setShowJoin(false)}
        title="加入班级"
        subtitle="输入老师提供的 6 位数字班级邀请码。"
        maxWidth="max-w-sm"
        footer={
          <>
            <button type="button" onClick={() => setShowJoin(false)} className="rounded-xl px-4 py-2 text-xs font-semibold text-[#78716c]">取消</button>
            <button type="button" onClick={handleJoin} className="rounded-xl bg-[#d4522e] px-5 py-2 text-xs font-bold text-white hover:bg-[#b84221]">立即加入</button>
          </>
        }
      >
        <input
          autoFocus
          value={inviteCode}
          onChange={(e) => setInviteCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
          onKeyDown={(e) => { if (e.key === 'Enter') handleJoin(); }}
          maxLength={6}
          inputMode="numeric"
          placeholder="000000"
          className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-4 py-3.5 text-center font-mono text-2xl font-extrabold tracking-[0.35em] text-[#18181b] outline-none focus:border-[#d4522e] focus:bg-white"
        />
      </Modal>

      {toast && (
        <div className="fixed bottom-6 left-1/2 z-50 -translate-x-1/2 rounded-full bg-[#121316] px-5 py-2.5 text-xs font-bold text-white shadow-xl">
          {toast}
        </div>
      )}
    </AppShell>
  );
}
