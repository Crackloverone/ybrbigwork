import { useEffect, useState, type ReactNode } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import {
  LayoutGrid, AudioWaveform, Bell, Cpu, LogOut, ShieldCheck,
  BookOpen, GraduationCap, Menu, X, KeyRound, ChevronRight, Radio, CheckCheck
} from 'lucide-react';
import { api, clearAuth, fmtDateTime, getUser, type User } from '../lib/api';
import { ModelConfigModal } from './ModelConfigModal';
import { Modal } from './Modal';

interface AppShellProps {
  title: string;
  subtitle?: string;
  actions?: ReactNode;
  children: ReactNode;
  fullBleed?: boolean;
}

export function AppShell({ title, subtitle, actions, children, fullBleed = false }: AppShellProps) {
  const user: User | null = getUser();
  const nav = useNavigate();
  const loc = useLocation();

  const [mobileOpen, setMobileOpen] = useState(false);
  const [drawerNotif, setDrawerNotif] = useState(false);
  const [showModel, setShowModel] = useState(false);
  const [showPwd, setShowPwd] = useState(false);
  const [pwdForm, setPwdForm] = useState({ old_password: '', new_password: '' });
  const [pwdMsg, setPwdMsg] = useState('');

  const [classes, setClasses] = useState<any[]>([]);
  const [vpEnrolled, setVpEnrolled] = useState<boolean | null>(null);
  const [notifs, setNotifs] = useState<any[]>([]);
  const [unread, setUnread] = useState(0);
  const [health, setHealth] = useState<any>(null);

  const loadSidebarData = () => {
    api('/api/health').then(setHealth).catch(() => {});
    if (!user) return;
    api('/api/voiceprint/me')
      .then((d) => setVpEnrolled(!!d.enrolled))
      .catch(() => {});
    api('/api/notifications?limit=30')
      .then((d) => {
        setNotifs(d.items || []);
        setUnread(d.unread || 0);
      })
      .catch(() => {});
    api('/api/classes')
      .then((d) => setClasses(d.classes || []))
      .catch(() => {});
  };

  useEffect(() => {
    loadSidebarData();
    const t = setInterval(loadSidebarData, 30000);
    return () => clearInterval(t);
  }, [loc.pathname]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setDrawerNotif(false);
        setMobileOpen(false);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const logout = async () => {
    try { await api('/api/auth/logout', { method: 'POST' }); } catch {}
    clearAuth();
    nav('/login', { replace: true });
  };

  const readAll = async () => {
    await api('/api/notifications/read', { method: 'POST' }).catch(() => {});
    setUnread(0);
    setNotifs((prev) => prev.map((n) => ({ ...n, is_read: 1 })));
  };

  const openNotif = async (n: any) => {
    setDrawerNotif(false);
    if (!n.is_read) {
      api(`/api/notifications/${n.id}/read`, { method: 'POST' }).catch(() => {});
      setNotifs((prev) => prev.map((x) => (x.id === n.id ? { ...x, is_read: 1 } : x)));
      setUnread((u) => Math.max(0, u - 1));
    }
    if (n.link) nav(n.link);
  };

  const changePwd = async () => {
    setPwdMsg('');
    if (pwdForm.new_password.length < 6) {
      setPwdMsg('新密码至少需要 6 位');
      return;
    }
    try {
      await api('/api/auth/password', { method: 'POST', json: pwdForm });
      setShowPwd(false);
      setPwdForm({ old_password: '', new_password: '' });
    } catch (e: any) {
      setPwdMsg(e.message || '修改失败');
    }
  };

  const llmBadge = health?.llm?.api_ready
    ? `API · ${health.llm.model}`
    : health?.llm?.ollama_model
      ? `Ollama · ${health.llm.ollama_model}`
      : 'AI 引擎设置';

  const homePath = user?.role === 'admin' ? '/admin' : '/portal';
  const initials = (user?.display_name || user?.username || 'U').slice(0, 1);

  const railContent = (
    <div className="flex h-full flex-col bg-[#121316] text-[#e7e5e4]">
      {/* Brand */}
      <div className="flex h-16 items-center justify-between border-b border-white/[0.07] px-5">
        <Link to={homePath} className="flex items-center gap-3" onClick={() => setMobileOpen(false)}>
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-[#d4522e] text-white shadow-lg shadow-[#d4522e]/25">
            <Radio className="h-4.5 w-4.5" />
          </div>
          <div>
            <div className="text-sm font-extrabold tracking-tight text-white">砚声智课</div>
            <div className="text-[10px] font-medium tracking-widest text-[#a8a29e] uppercase">ClassFlow Studio</div>
          </div>
        </Link>
        <button
          type="button"
          onClick={() => setMobileOpen(false)}
          className="rounded-lg p-1.5 text-[#a8a29e] hover:bg-white/10 lg:hidden"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* Main Nav */}
      <div className="dark-scroll flex-1 overflow-y-auto px-3 py-4 space-y-6">
        <div className="space-y-1">
          <div className="px-3 pb-1 text-[10px] font-bold tracking-wider text-[#78716c] uppercase">核心空间</div>
          <Link
            to={homePath}
            onClick={() => setMobileOpen(false)}
            className={`flex items-center gap-3 rounded-xl px-3 py-2.5 text-xs font-semibold transition ${
              loc.pathname === '/portal' || loc.pathname === '/admin'
                ? 'bg-white/[0.11] text-white'
                : 'text-[#a8a29e] hover:bg-white/[0.06] hover:text-white'
            }`}
          >
            <LayoutGrid className="h-4 w-4 shrink-0 text-[#d4522e]" />
            <span>{user?.role === 'admin' ? '平台总控台' : '教学工作台'}</span>
          </Link>

          <Link
            to="/voiceprint"
            onClick={() => setMobileOpen(false)}
            className={`flex items-center justify-between gap-2 rounded-xl px-3 py-2.5 text-xs font-semibold transition ${
              loc.pathname === '/voiceprint'
                ? 'bg-white/[0.11] text-white'
                : 'text-[#a8a29e] hover:bg-white/[0.06] hover:text-white'
            }`}
          >
            <span className="flex items-center gap-3">
              <AudioWaveform className="h-4 w-4 shrink-0 text-[#14b8a6]" />
              <span>声纹身份中心</span>
            </span>
            {vpEnrolled === true ? (
              <span className="inline-flex items-center gap-1 rounded-full bg-[#0d9488]/20 px-2 py-0.5 text-[10px] font-bold text-[#5eead4]">
                <span className="h-1.5 w-1.5 rounded-full bg-[#14b8a6]" /> 已绑定
              </span>
            ) : vpEnrolled === false ? (
              <span className="inline-flex items-center gap-1 rounded-full bg-[#d4522e]/20 px-2 py-0.5 text-[10px] font-bold text-[#fdba74]">
                待注册
              </span>
            ) : null}
          </Link>
        </div>

        {/* Classes quick switch */}
        {classes.length > 0 && (
          <div className="space-y-1">
            <div className="px-3 pb-1 text-[10px] font-bold tracking-wider text-[#78716c] uppercase">
              快捷班级 ({classes.length})
            </div>
            {classes.slice(0, 8).map((c) => {
              const active = loc.pathname === `/classes/${c.id}`;
              return (
                <Link
                  key={c.id}
                  to={`/classes/${c.id}`}
                  onClick={() => setMobileOpen(false)}
                  className={`flex items-center justify-between gap-2 rounded-xl px-3 py-2 text-xs font-medium transition ${
                    active
                      ? 'bg-[#d4522e]/18 text-white'
                      : 'text-[#a8a29e] hover:bg-white/[0.06] hover:text-white'
                  }`}
                >
                  <span className="truncate">{c.name}</span>
                  {c.active_session ? (
                    <span className="h-2 w-2 shrink-0 rounded-full bg-[#14b8a6] ring-4 ring-[#14b8a6]/20" title="正在上课" />
                  ) : (
                    <ChevronRight className="h-3 w-3 shrink-0 opacity-40" />
                  )}
                </Link>
              );
            })}
          </div>
        )}

        {/* Tools */}
        <div className="space-y-1">
          <div className="px-3 pb-1 text-[10px] font-bold tracking-wider text-[#78716c] uppercase">系统工具</div>
          <button
            type="button"
            onClick={() => { setDrawerNotif(true); setMobileOpen(false); }}
            className="flex w-full items-center justify-between rounded-xl px-3 py-2.5 text-xs font-semibold text-[#a8a29e] transition hover:bg-white/[0.06] hover:text-white"
          >
            <span className="flex items-center gap-3">
              <Bell className="h-4 w-4 shrink-0" />
              <span>消息通知</span>
            </span>
            {unread > 0 && (
              <span className="rounded-full bg-[#d4522e] px-2 py-0.5 text-[10px] font-bold text-white tabular-nums">
                {unread > 99 ? '99+' : unread}
              </span>
            )}
          </button>

          {user && ['teacher', 'admin'].includes(user.role) && (
            <button
              type="button"
              onClick={() => { setShowModel(true); setMobileOpen(false); }}
              className="flex w-full items-center justify-between gap-2 rounded-xl px-3 py-2.5 text-xs font-semibold text-[#a8a29e] transition hover:bg-white/[0.06] hover:text-white"
            >
              <span className="flex items-center gap-3 truncate">
                <Cpu className="h-4 w-4 shrink-0" />
                <span className="truncate">{llmBadge}</span>
              </span>
            </button>
          )}
        </div>
      </div>

      {/* Bottom User Identity Card */}
      {user && (
        <div className="border-t border-white/[0.07] p-3">
          <div className="flex items-center gap-3 rounded-xl bg-white/[0.05] px-3 py-2.5">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[#d4522e]/25 text-xs font-extrabold text-[#fda486]">
              {initials}
            </div>
            <div className="min-w-0 flex-1">
              <div className="truncate text-xs font-bold text-white">{user.display_name}</div>
              <div className="flex items-center gap-1 text-[10px] text-[#a8a29e]">
                {user.role === 'admin' ? <ShieldCheck className="h-3 w-3 text-[#f59e0b]" /> :
                 user.role === 'teacher' ? <BookOpen className="h-3 w-3 text-[#d4522e]" /> :
                 <GraduationCap className="h-3 w-3 text-[#14b8a6]" />}
                <span>{user.role_label}</span>
              </div>
            </div>
            <button
              type="button"
              onClick={() => setShowPwd(true)}
              title="修改密码"
              className="rounded-lg p-1.5 text-[#a8a29e] hover:bg-white/10 hover:text-white"
            >
              <KeyRound className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={logout}
              title="退出登录"
              className="rounded-lg p-1.5 text-[#a8a29e] hover:bg-[#dc2626]/20 hover:text-[#fca5a5]"
            >
              <LogOut className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}
    </div>
  );

  return (
    <div className="flex min-h-screen bg-[#f6f5f0] text-[#18181b]">
      {/* Desktop Left Obsidian Rail */}
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-64 shrink-0 lg:block">
        {railContent}
      </aside>

      {/* Mobile Drawer Rail */}
      {mobileOpen && (
        <div
          className="fixed inset-0 z-50 flex bg-black/50 lg:hidden"
          onMouseDown={(e) => { if (e.target === e.currentTarget) setMobileOpen(false); }}
        >
          <div className="w-64 shadow-2xl">{railContent}</div>
        </div>
      )}

      {/* Main Content Area */}
      <div className="flex min-w-0 flex-1 flex-col lg:pl-64">
        <header className="sticky top-0 z-20 flex h-16 shrink-0 items-center justify-between gap-4 border-b border-[#e6e3db] bg-[#f6f5f0]/90 px-4 backdrop-blur-md sm:px-7">
          <div className="flex min-w-0 items-center gap-3">
            <button
              type="button"
              onClick={() => setMobileOpen(true)}
              className="rounded-xl border border-[#e6e3db] bg-white p-2 text-[#57534e] lg:hidden"
            >
              <Menu className="h-4 w-4" />
            </button>
            <div className="min-w-0">
              <h1 className="truncate text-base font-extrabold tracking-tight text-[#18181b] sm:text-lg">{title}</h1>
              {subtitle && <p className="truncate text-[11px] text-[#64635e]">{subtitle}</p>}
            </div>
          </div>
          {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
        </header>

        <main className={fullBleed ? 'flex-1' : 'mx-auto w-full max-w-6xl flex-1 px-4 py-6 sm:px-7'}>
          {children}
        </main>
      </div>

      {/* Slide-over Notification Drawer */}
      {drawerNotif && (
        <div
          className="fixed inset-0 z-50 flex justify-end bg-[#121316]/45 backdrop-blur-[1px]"
          onMouseDown={(e) => { if (e.target === e.currentTarget) setDrawerNotif(false); }}
        >
          <div className="flex h-full w-full max-w-sm flex-col border-l border-[#e6e3db] bg-white shadow-2xl">
            <div className="flex items-center justify-between border-b border-[#efede6] px-5 py-4">
              <div>
                <h3 className="text-sm font-bold text-[#18181b]">消息通知</h3>
                <p className="text-[11px] text-[#78716c]">{unread > 0 ? `${unread} 条未读` : '全部已读'}</p>
              </div>
              <div className="flex items-center gap-2">
                {unread > 0 && (
                  <button
                    type="button"
                    onClick={readAll}
                    className="inline-flex items-center gap-1 rounded-lg bg-[#fdf1ec] px-2.5 py-1 text-[11px] font-bold text-[#d4522e] hover:bg-[#fae2d7]"
                  >
                    <CheckCheck className="h-3.5 w-3.5" /> 全部已读
                  </button>
                )}
                <button type="button" onClick={() => setDrawerNotif(false)} className="rounded-lg p-1 text-[#78716c] hover:bg-[#f6f5f0]">
                  <X className="h-4 w-4" />
                </button>
              </div>
            </div>
            <div className="flex-1 divide-y divide-[#f3f1ea] overflow-y-auto">
              {notifs.length === 0 ? (
                <div className="py-16 text-center text-xs text-[#a8a29e]">暂无通知消息</div>
              ) : (
                notifs.map((n) => (
                  <button
                    key={n.id}
                    type="button"
                    onClick={() => openNotif(n)}
                    className={`block w-full px-5 py-3.5 text-left transition ${
                      n.is_read ? 'hover:bg-[#faf9f6]' : 'bg-[#fdf1ec]/55 hover:bg-[#fdf1ec]'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <span className="flex items-center gap-1.5 text-xs font-bold text-[#18181b]">
                        {!n.is_read && <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[#d4522e]" />}
                        {n.title}
                      </span>
                      <span className="shrink-0 text-[10px] text-[#a8a29e] tabular-nums">{fmtDateTime(n.created_at)}</span>
                    </div>
                    {n.body && <p className="mt-1 line-clamp-2 text-[11px] leading-relaxed text-[#64635e]">{n.body}</p>}
                  </button>
                ))
              )}
            </div>
          </div>
        </div>
      )}

      {/* Change Password Modal */}
      <Modal
        open={showPwd}
        onClose={() => { setShowPwd(false); setPwdMsg(''); }}
        title="修改登录密码"
        maxWidth="max-w-sm"
        footer={
          <>
            <button type="button" onClick={() => setShowPwd(false)} className="rounded-xl border border-[#e6e3db] bg-white px-4 py-2 text-xs font-semibold text-[#57534e]">取消</button>
            <button type="button" onClick={changePwd} className="rounded-xl bg-[#d4522e] px-4 py-2 text-xs font-bold text-white hover:bg-[#b84221]">保存新密码</button>
          </>
        }
      >
        <div className="space-y-3">
          <div>
            <label className="mb-1 block text-xs font-semibold text-[#57534e]">原密码</label>
            <input
              type="password"
              value={pwdForm.old_password}
              onChange={(e) => setPwdForm({ ...pwdForm, old_password: e.target.value })}
              className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm outline-none focus:border-[#d4522e] focus:bg-white"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-semibold text-[#57534e]">新密码（至少 6 位）</label>
            <input
              type="password"
              value={pwdForm.new_password}
              onChange={(e) => setPwdForm({ ...pwdForm, new_password: e.target.value })}
              onKeyDown={(e) => { if (e.key === 'Enter') changePwd(); }}
              className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2 text-sm outline-none focus:border-[#d4522e] focus:bg-white"
            />
          </div>
          {pwdMsg && <p className="text-xs font-semibold text-[#dc2626]">{pwdMsg}</p>}
        </div>
      </Modal>

      <ModelConfigModal open={showModel} onClose={() => setShowModel(false)} onSaved={loadSidebarData} />
    </div>
  );
}
