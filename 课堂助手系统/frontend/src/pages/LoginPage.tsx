import { useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Radio, AudioWaveform, Brain, BookOpen, GraduationCap,
  ShieldCheck, ArrowRight, Sparkles
} from 'lucide-react';
import { api, setAuth, type User } from '../lib/api';

export function LoginPage() {
  const nav = useNavigate();
  const [tab, setTab] = useState<'login' | 'register'>('login');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [role, setRole] = useState<'student' | 'teacher'>('student');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError('');
    setLoading(true);
    try {
      const path = tab === 'login' ? '/api/auth/login' : '/api/auth/register';
      const body = tab === 'login'
        ? { username: username.trim(), password }
        : { username: username.trim(), password, display_name: (displayName || username).trim(), role };
      const res = await api<{ token: string; user: User }>(path, { method: 'POST', json: body });
      setAuth(res.token, res.user);
      nav(res.user.role === 'admin' ? '/admin' : '/portal', { replace: true });
    } catch (err: any) {
      setError(err.message || '操作失败，请检查输入');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="grid min-h-screen grid-cols-1 bg-[#f6f5f0] lg:grid-cols-12">
      {/* 左侧深色曜石声学演播视觉区 */}
      <div className="relative flex flex-col justify-between overflow-hidden bg-[#121316] p-8 text-[#e7e5e4] lg:col-span-6 lg:p-14">
        <div
          className="pointer-events-none absolute -right-24 -top-24 h-80 w-80 rounded-full opacity-20 blur-3xl"
          style={{ background: 'radial-gradient(circle, #d4522e 0%, transparent 70%)' }}
        />
        <div
          className="pointer-events-none absolute -bottom-24 -left-16 h-72 w-72 rounded-full opacity-15 blur-3xl"
          style={{ background: 'radial-gradient(circle, #0d9488 0%, transparent 70%)' }}
        />

        <div className="relative z-10">
          <div className="inline-flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-[#d4522e] text-white shadow-lg shadow-[#d4522e]/30">
              <Radio className="h-5 w-5" />
            </div>
            <div>
              <div className="text-base font-extrabold tracking-tight text-white">砚声智课</div>
              <div className="text-[10px] font-semibold tracking-[0.2em] text-[#a8a29e] uppercase">ClassFlow Studio 2.0</div>
            </div>
          </div>

          <h1 className="mt-10 text-3xl font-extrabold leading-[1.2] tracking-tight text-white sm:text-4xl">
            声入课堂，<br />
            <span className="text-[#f27855]">实时沉淀</span>每一节知识资产。
          </h1>
          <p className="mt-4 max-w-md text-sm leading-relaxed text-[#a8a29e]">
            面向高校与智慧教室的下一代教学工作台：课前个人声纹身份绑定、超星式课程表与签到、毫秒级近三行实时字幕、知识库语义摘要、原声时间轴回听与交互式思维导图。
          </p>

          {/* 沉浸式三行实时字幕预览卡片 */}
          <div className="mt-8 rounded-2xl border border-white/10 bg-white/[0.04] p-5 backdrop-blur-sm">
            <div className="mb-3 flex items-center justify-between text-[11px]">
              <span className="inline-flex items-center gap-1.5 font-bold text-[#5eead4]">
                <span className="h-2 w-2 rounded-full bg-[#14b8a6]" /> 实时近三行字幕引擎 · 声纹已验证
              </span>
              <span className="font-mono text-[#a8a29e]">Silero VAD + 2-Pass ASR</span>
            </div>
            <div className="space-y-2 text-xs leading-relaxed">
              <div className="rounded-lg bg-white/[0.03] px-3 py-2 text-[#78716c]">
                <span className="mr-2 font-bold text-[#a8a29e]">师</span>前序遍历先访问根节点，再递归遍历左子树与右子树。
              </div>
              <div className="rounded-lg bg-white/[0.05] px-3 py-2 text-[#d6d3d1]">
                <span className="mr-2 font-bold text-[#f27855]">师</span>中序遍历对二叉搜索树非常关键，结果一定严格递增有序。
              </div>
              <div className="rounded-lg border-l-2 border-[#d4522e] bg-white/[0.09] px-3 py-2 font-semibold text-white">
                <span className="mr-2 font-bold text-[#5eead4]">师</span>今天的课后作业是完成教材第45页第2题<span className="text-[#a8a29e]">，下周一交…</span>
              </div>
            </div>
          </div>
        </div>

        <div className="relative z-10 mt-10 grid grid-cols-3 gap-3 border-t border-white/10 pt-6 text-xs">
          <div>
            <AudioWaveform className="h-4 w-4 text-[#14b8a6]" />
            <div className="mt-2 font-bold text-white">独立声纹身份</div>
            <div className="mt-0.5 text-[11px] text-[#78716c]">课前录入 · 一人一纹</div>
          </div>
          <div>
            <Sparkles className="h-4 w-4 text-[#f27855]" />
            <div className="mt-2 font-bold text-white">知识库优先对齐</div>
            <div className="mt-0.5 text-[11px] text-[#78716c]">本地 Ollama / API 双模</div>
          </div>
          <div>
            <Brain className="h-4 w-4 text-[#fbbf24]" />
            <div className="mt-2 font-bold text-white">三大内容沉淀</div>
            <div className="mt-0.5 text-[11px] text-[#78716c]">摘要 · 回听 · Markmap</div>
          </div>
        </div>
      </div>

      {/* 右侧暖纸白认证表单 */}
      <div className="flex items-center justify-center p-6 sm:p-12 lg:col-span-6">
        <div className="w-full max-w-md">
          <div className="mb-7">
            <h2 className="text-2xl font-extrabold tracking-tight text-[#18181b]">
              {tab === 'login' ? '登录你的教学空间' : '创建新账号'}
            </h2>
            <p className="mt-1 text-xs text-[#64635e]">
              {tab === 'login' ? '支持学生、教师与管理员三种身份无缝进入' : '选择你的课堂身份，立即加入或创建班级'}
            </p>
          </div>

          <div className="mb-6 grid grid-cols-2 rounded-xl border border-[#e6e3db] bg-[#efede6] p-1">
            <button
              type="button"
              onClick={() => { setTab('login'); setError(''); }}
              className={`rounded-lg py-2 text-xs font-bold transition ${
                tab === 'login' ? 'bg-white text-[#18181b] shadow-xs' : 'text-[#64635e] hover:text-[#18181b]'
              }`}
            >
              账号登录
            </button>
            <button
              type="button"
              onClick={() => { setTab('register'); setError(''); }}
              className={`rounded-lg py-2 text-xs font-bold transition ${
                tab === 'register' ? 'bg-white text-[#18181b] shadow-xs' : 'text-[#64635e] hover:text-[#18181b]'
              }`}
            >
              新用户注册
            </button>
          </div>

          <form onSubmit={submit} className="space-y-4 rounded-2xl border border-[#e6e3db] bg-white p-6 shadow-xs">
            <div>
              <label className="mb-1.5 block text-xs font-bold text-[#44403c]">用户名 / 学号 / 工号</label>
              <input
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                required
                minLength={3}
                autoFocus
                placeholder="例如：teacher01 / 2024001 / admin"
                className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2.5 text-sm outline-none transition focus:border-[#d4522e] focus:bg-white focus:ring-4 focus:ring-[#d4522e]/10"
              />
            </div>

            <div>
              <label className="mb-1.5 block text-xs font-bold text-[#44403c]">密码</label>
              <input
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                minLength={6}
                placeholder="至少 6 位登录密码"
                className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2.5 text-sm outline-none transition focus:border-[#d4522e] focus:bg-white focus:ring-4 focus:ring-[#d4522e]/10"
              />
            </div>

            {tab === 'register' && (
              <>
                <div>
                  <label className="mb-1.5 block text-xs font-bold text-[#44403c]">真实姓名（用于点名、签到与声纹绑定）</label>
                  <input
                    value={displayName}
                    onChange={(e) => setDisplayName(e.target.value)}
                    required
                    placeholder="例如：张伟 / 王教授"
                    className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2.5 text-sm outline-none transition focus:border-[#d4522e] focus:bg-white focus:ring-4 focus:ring-[#d4522e]/10"
                  />
                </div>
                <div>
                  <label className="mb-1.5 block text-xs font-bold text-[#44403c]">身份类型</label>
                  <div className="grid grid-cols-2 gap-3">
                    <button
                      type="button"
                      onClick={() => setRole('student')}
                      className={`flex items-center justify-center gap-2 rounded-xl border py-2.5 text-xs font-bold transition ${
                        role === 'student'
                          ? 'border-[#0d9488] bg-[#ecfdf5] text-[#0f766e]'
                          : 'border-[#e6e3db] bg-[#faf9f6] text-[#57534e] hover:bg-white'
                      }`}
                    >
                      <GraduationCap className="h-4 w-4" /> 我是学生
                    </button>
                    <button
                      type="button"
                      onClick={() => setRole('teacher')}
                      className={`flex items-center justify-center gap-2 rounded-xl border py-2.5 text-xs font-bold transition ${
                        role === 'teacher'
                          ? 'border-[#d4522e] bg-[#fdf1ec] text-[#b84221]'
                          : 'border-[#e6e3db] bg-[#faf9f6] text-[#57534e] hover:bg-white'
                      }`}
                    >
                      <BookOpen className="h-4 w-4" /> 我是老师
                    </button>
                  </div>
                </div>
              </>
            )}

            {error && (
              <div className="rounded-xl border border-[#fecaca] bg-[#fef2f2] px-3.5 py-2.5 text-xs font-semibold text-[#dc2626]">
                {error}
              </div>
            )}

            <button
              type="submit"
              disabled={loading}
              className="flex w-full items-center justify-center gap-2 rounded-xl bg-[#d4522e] py-3 text-sm font-bold text-white shadow-md shadow-[#d4522e]/20 transition hover:bg-[#b84221] disabled:opacity-50"
            >
              <span>{loading ? '正在处理…' : tab === 'login' ? '进入工作台' : '注册并进入'}</span>
              <ArrowRight className="h-4 w-4" />
            </button>
          </form>

          <div className="mt-5 flex items-center gap-2.5 rounded-xl border border-[#e6e3db] bg-white/70 px-4 py-3 text-xs text-[#64635e]">
            <ShieldCheck className="h-4 w-4 shrink-0 text-[#0d9488]" />
            <span>管理员默认账号 <code className="rounded bg-[#efede6] px-1.5 py-0.5 font-mono font-bold text-[#18181b]">admin / admin123</code> · 所有语音与数据优先本机留存</span>
          </div>
        </div>
      </div>
    </div>
  );
}
