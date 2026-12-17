import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Users, Building2, Radio, BookOpen, Download, UserPlus, RefreshCw } from 'lucide-react';
import { AppShell } from '../components/AppShell';
import { EChartBox } from '../components/EChartBox';
import { Modal } from '../components/Modal';
import { api, fmtDateTime, getToken, getUser } from '../lib/api';

export function AdminPage() {
  const user = getUser();
  const nav = useNavigate();
  const [overview, setOverview] = useState<any>(null);
  const [users, setUsers] = useState<any[]>([]);
  const [classes, setClasses] = useState<any[]>([]);
  const [audit, setAudit] = useState<any[]>([]);
  const [showNew, setShowNew] = useState(false);
  const [form, setForm] = useState({ username: '', display_name: '', password: '', role: 'teacher' });
  const [toast, setToast] = useState('');

  const flash = (m: string) => { setToast(m); window.setTimeout(() => setToast(''), 2600); };

  const load = async () => {
    try {
      const [ov, us, cl, au] = await Promise.all([
        api('/api/admin/overview'),
        api('/api/admin/users'),
        api('/api/classes'),
        api('/api/admin/audit?limit=40'),
      ]);
      setOverview(ov);
      setUsers(us.users || []);
      setClasses(cl.classes || []);
      setAudit(au.items || []);
    } catch (e: any) {
      flash(e.message);
    }
  };

  useEffect(() => {
    if (!user || user.role !== 'admin') { nav('/login'); return; }
    load();
  }, []);

  const createUser = async () => {
    if (!form.username.trim() || !form.display_name.trim() || form.password.length < 6) {
      return flash('请填写完整账号信息（密码至少 6 位）');
    }
    try {
      await api('/api/admin/users', { method: 'POST', json: form });
      setShowNew(false);
      setForm({ username: '', display_name: '', password: '', role: 'teacher' });
      flash('系统账号创建成功');
      load();
    } catch (e: any) {
      flash(e.message);
    }
  };

  const toggleUser = async (u: any) => {
    try {
      await api(`/api/admin/users/${u.id}`, {
        method: 'PATCH',
        json: { status: u.status === 'active' ? 'disabled' : 'active' },
      });
      flash('账号状态已更新');
      load();
    } catch (e: any) {
      flash(e.message);
    }
  };

  const pieOpt = {
    tooltip: { trigger: 'item' },
    legend: { bottom: 0, textStyle: { fontSize: 12, color: '#57534e' } },
    series: [{
      type: 'pie', radius: ['46%', '72%'],
      itemStyle: { borderRadius: 6, borderColor: '#fff', borderWidth: 2 },
      label: { show: false },
      data: [
        { value: overview?.users?.student || 0, name: '学生', itemStyle: { color: '#0d9488' } },
        { value: overview?.users?.teacher || 0, name: '教师', itemStyle: { color: '#d4522e' } },
        { value: overview?.users?.admin || 0, name: '管理员', itemStyle: { color: '#d97706' } },
      ],
    }],
  };

  return (
    <AppShell
      title="平台总控台"
      subtitle="三角色账号管理、班级运行监管、声纹绑定监控与数据库备份"
      actions={
        <>
          <button type="button" onClick={load} className="inline-flex items-center gap-1.5 rounded-xl border border-[#e6e3db] bg-white px-3 py-2 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]">
            <RefreshCw className="h-3.5 w-3.5" /> 刷新
          </button>
          <a href={`/api/admin/backup?token=${encodeURIComponent(getToken())}`} className="inline-flex items-center gap-1.5 rounded-xl border border-[#e6e3db] bg-white px-3 py-2 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]">
            <Download className="h-3.5 w-3.5" /> 备份数据库
          </a>
          <button type="button" onClick={() => setShowNew(true)} className="inline-flex items-center gap-1.5 rounded-xl bg-[#d4522e] px-4 py-2 text-xs font-bold text-white hover:bg-[#b84221]">
            <UserPlus className="h-3.5 w-3.5" /> 新建账号
          </button>
        </>
      }
    >
      <div className="space-y-6">
        <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
          {[
            { label: '平台用户', val: (overview?.users?.student || 0) + (overview?.users?.teacher || 0) + (overview?.users?.admin || 0), sub: `师 ${overview?.users?.teacher || 0} · 生 ${overview?.users?.student || 0}`, icon: Users, color: 'text-[#d4522e] bg-[#fdf1ec]' },
            { label: '班级 / 课程', val: `${overview?.classes || 0} / ${overview?.courses || 0}`, sub: '教学组织规模', icon: Building2, color: 'text-[#0d9488] bg-[#ecfdf5]' },
            { label: '累计课次', val: overview?.sessions || 0, sub: `${overview?.active_sessions || 0} 节进行中`, icon: Radio, color: 'text-[#d97706] bg-[#fffbeb]' },
            { label: '知识库 / 字幕句', val: `${overview?.knowledge_docs || 0} / ${overview?.transcript_items || 0}`, sub: '沉淀知识资产', icon: BookOpen, color: 'text-[#18181b] bg-[#efede6]' },
          ].map((k) => (
            <div key={k.label} className="rounded-2xl border border-[#e6e3db] bg-white p-5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-semibold text-[#78716c]">{k.label}</span>
                <span className={`rounded-xl p-2 ${k.color}`}><k.icon className="h-4 w-4" /></span>
              </div>
              <div className="mt-3 font-mono text-2xl font-extrabold text-[#18181b] tabular-nums">{k.val}</div>
              <div className="mt-1 text-xs text-[#a8a29e]">{k.sub}</div>
            </div>
          ))}
        </div>

        <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
          <div className="rounded-2xl border border-[#e6e3db] bg-white p-5 lg:col-span-4">
            <h3 className="text-sm font-bold text-[#18181b]">角色构成</h3>
            <EChartBox option={pieOpt} height={240} />
          </div>
          <div className="rounded-2xl border border-[#e6e3db] bg-white p-5 lg:col-span-8">
            <h3 className="mb-3 text-sm font-bold text-[#18181b]">全平台班级（{classes.length}）</h3>
            <div className="max-h-60 overflow-y-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-[#efede6] text-[#78716c]">
                  <tr><th className="py-2">班级名称</th><th>班主任</th><th>学生数</th><th>课程数</th><th>操作</th></tr>
                </thead>
                <tbody className="divide-y divide-[#f3f1ea]">
                  {classes.map((c) => (
                    <tr key={c.id} className="hover:bg-[#faf9f6]">
                      <td className="py-2.5 font-bold text-[#18181b]">{c.name}</td>
                      <td>{c.teacher_name}</td>
                      <td className="tabular-nums">{c.members?.length || 0}</td>
                      <td className="tabular-nums">{c.courses?.length || 0}</td>
                      <td><button type="button" onClick={() => nav(`/classes/${c.id}`)} className="font-bold text-[#d4522e] hover:underline">查看看板</button></td>
                    </tr>
                  ))}
                  {classes.length === 0 && <tr><td colSpan={5} className="py-8 text-center text-[#a8a29e]">暂无班级</td></tr>}
                </tbody>
              </table>
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
          <div className="rounded-2xl border border-[#e6e3db] bg-white p-5 lg:col-span-7">
            <h3 className="mb-3 text-sm font-bold text-[#18181b]">账号管理（{users.length}）</h3>
            <div className="max-h-80 overflow-y-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-[#efede6] text-[#78716c]">
                  <tr><th className="py-2">姓名</th><th>用户名</th><th>角色</th><th>状态</th><th>操作</th></tr>
                </thead>
                <tbody className="divide-y divide-[#f3f1ea]">
                  {users.map((u) => (
                    <tr key={u.id} className="hover:bg-[#faf9f6]">
                      <td className="py-2.5 font-bold text-[#18181b]">{u.display_name}</td>
                      <td className="font-mono text-[#78716c]">{u.username}</td>
                      <td><span className="rounded-md bg-[#f6f5f0] px-2 py-0.5 font-semibold text-[#57534e]">{u.role_label}</span></td>
                      <td>
                        <span className={`rounded-full px-2 py-0.5 font-bold ${u.status === 'active' ? 'bg-[#ecfdf5] text-[#0d9488]' : 'bg-[#fef2f2] text-[#dc2626]'}`}>
                          {u.status === 'active' ? '正常' : '已停用'}
                        </span>
                      </td>
                      <td>
                        {u.id !== user?.id && (
                          <button type="button" onClick={() => toggleUser(u)} className="font-bold text-[#d4522e] hover:underline">
                            {u.status === 'active' ? '停用' : '启用'}
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="rounded-2xl border border-[#e6e3db] bg-white p-5 lg:col-span-5">
            <h3 className="mb-3 text-sm font-bold text-[#18181b]">操作审计日志</h3>
            <div className="max-h-80 space-y-2 overflow-y-auto">
              {audit.map((a) => (
                <div key={a.id} className="flex items-center justify-between gap-2 rounded-xl border border-[#efede6] bg-[#faf9f6] px-3 py-2 text-xs">
                  <div className="min-w-0 truncate">
                    <span className="font-bold text-[#18181b]">{a.action}</span>
                    {a.detail && <span className="ml-2 text-[#64635e]">{a.detail}</span>}
                  </div>
                  <span className="shrink-0 text-[11px] text-[#a8a29e] tabular-nums">{fmtDateTime(a.created_at)}</span>
                </div>
              ))}
              {audit.length === 0 && <p className="py-8 text-center text-xs text-[#a8a29e]">暂无审计记录</p>}
            </div>
          </div>
        </div>
      </div>

      <Modal
        open={showNew}
        onClose={() => setShowNew(false)}
        title="新建系统账号"
        maxWidth="max-w-md"
        footer={
          <>
            <button type="button" onClick={() => setShowNew(false)} className="rounded-xl px-4 py-2 text-xs font-semibold text-[#78716c]">取消</button>
            <button type="button" onClick={createUser} className="rounded-xl bg-[#d4522e] px-5 py-2 text-xs font-bold text-white hover:bg-[#b84221]">创建账号</button>
          </>
        }
      >
        <div className="space-y-3">
          <input placeholder="用户名" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2 text-sm outline-none focus:border-[#d4522e] focus:bg-white" />
          <input placeholder="显示姓名" value={form.display_name} onChange={(e) => setForm({ ...form, display_name: e.target.value })} className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2 text-sm outline-none focus:border-[#d4522e] focus:bg-white" />
          <input type="password" placeholder="初始密码（至少6位）" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2 text-sm outline-none focus:border-[#d4522e] focus:bg-white" />
          <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })} className="w-full rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3.5 py-2 text-sm outline-none focus:border-[#d4522e] focus:bg-white">
            <option value="student">学生</option>
            <option value="teacher">教师</option>
            <option value="admin">管理员</option>
          </select>
        </div>
      </Modal>

      {toast && <div className="fixed bottom-6 left-1/2 z-50 -translate-x-1/2 rounded-full bg-[#121316] px-5 py-2.5 text-xs font-bold text-white shadow-xl">{toast}</div>}
    </AppShell>
  );
}
