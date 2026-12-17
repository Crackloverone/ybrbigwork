import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  AudioWaveform, Mic, Square, ShieldCheck, RefreshCw, Trash2,
  CheckCircle2, AlertCircle, Fingerprint, Users, Loader2, Sparkles
} from 'lucide-react';
import { AppShell } from '../components/AppShell';
import { ConfirmDialog } from '../components/Modal';
import { api, fmtDateTime, getToken, getUser } from '../lib/api';
import { listMicDevices, PcmClipRecorder } from '../lib/audio';

const IDLE_BARS = Array.from({ length: 20 }, (_, i) => 14 + ((i * 19) % 18));

export function VoiceprintPage() {
  const user = getUser();
  const nav = useNavigate();

  const [info, setInfo] = useState<any>(null);
  const [directory, setDirectory] = useState<any[]>([]);
  const [mics, setMics] = useState<MediaDeviceInfo[]>([]);
  const [selectedMic, setSelectedMic] = useState('');
  const [promptIdx, setPromptIdx] = useState(0);

  // Enrollment recording state
  const recRef = useRef<PcmClipRecorder | null>(null);
  const timerRef = useRef<number | null>(null);
  const [mode, setMode] = useState<'idle' | 'enrolling' | 'verifying'>('idle');
  const [elapsed, setElapsed] = useState(0);
  const [bars, setBars] = useState<number[]>(IDLE_BARS);
  const [submitting, setSubmitting] = useState(false);

  // Results & UI state
  const [verifyResult, setVerifyResult] = useState<any>(null);
  const [confirmDel, setConfirmDel] = useState(false);
  const [toast, setToast] = useState<{ ok: boolean; text: string } | null>(null);

  const flash = (text: string, ok = true) => {
    setToast({ ok, text });
    window.setTimeout(() => setToast(null), 3200);
  };

  const loadAll = async () => {
    try {
      const [me, dir] = await Promise.all([
        api('/api/voiceprint/me'),
        api('/api/voiceprint/directory'),
      ]);
      setInfo(me);
      setDirectory(dir.items || []);
    } catch (e: any) {
      flash(e.message || '加载声纹状态失败', false);
    }
  };

  useEffect(() => {
    if (!user) { nav('/login'); return; }
    loadAll();
    listMicDevices().then(setMics).catch(() => {});
    return () => {
      if (timerRef.current) window.clearInterval(timerRef.current);
      recRef.current?.abort();
    };
  }, []);

  const stopTimer = () => {
    if (timerRef.current) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
  };

  const finishCapture = async (kind: 'enrolling' | 'verifying') => {
    stopTimer();
    const pcm = recRef.current?.stop();
    setMode('idle');
    setBars(IDLE_BARS);
    if (!pcm || pcm.byteLength < 6400) {
      flash('录音时间过短，请清晰朗读 3 秒以上', false);
      return;
    }
    setSubmitting(true);
    try {
      const url = kind === 'enrolling' ? '/api/voiceprint/enroll' : '/api/voiceprint/verify';
      const res = await fetch(url, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${getToken()}`,
          'Content-Type': 'application/octet-stream',
        },
        body: new Blob([pcm.buffer as ArrayBuffer]),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || '声纹处理失败');
      if (kind === 'enrolling') {
        flash(data.message || '个人身份声纹注册成功');
        setVerifyResult(null);
        await loadAll();
      } else {
        setVerifyResult(data);
        flash(data.message || '核验完成', !!data.matched);
      }
    } catch (e: any) {
      flash(e.message || '请求失败', false);
    } finally {
      setSubmitting(false);
      setElapsed(0);
    }
  };

  const startCapture = async (kind: 'enrolling' | 'verifying') => {
    if (mode !== 'idle' || submitting) return;
    const maxSec = kind === 'enrolling' ? 10 : 4;
    try {
      setVerifyResult(null);
      setElapsed(0);
      const rec = new PcmClipRecorder();
      recRef.current = rec;
      await rec.start((_rms, b) => setBars(b), selectedMic || undefined);
      setMode(kind);
      const t0 = Date.now();
      timerRef.current = window.setInterval(() => {
        const sec = (Date.now() - t0) / 1000;
        setElapsed(sec);
        if (sec >= maxSec) {
          finishCapture(kind);
        }
      }, 100);
    } catch (e: any) {
      flash(`麦克风启动失败：${e.message}`, false);
    }
  };

  const handleDelete = async () => {
    setConfirmDel(false);
    try {
      await api('/api/voiceprint/me', { method: 'DELETE' });
      setVerifyResult(null);
      flash('已清除当前账号的个人声纹');
      await loadAll();
    } catch (e: any) {
      flash(e.message || '删除失败', false);
    }
  };

  const prompts: string[] = info?.prompts || [
    '同学们好，欢迎来到今天的专业课程。请大家打开教材和笔记，我们首先回顾上节课的核心概念，接着进入今天的重点内容讲解。',
  ];
  const currentPrompt = prompts[promptIdx % prompts.length];
  const profile = info?.profile;
  const engineReady = info?.engine?.ready;

  return (
    <AppShell
      title="声纹身份中心"
      subtitle="一人一纹 · 课前完成 3D-Speaker 512 维个人声纹绑定，上课自动护航主讲人识别"
      actions={
        <button
          type="button"
          onClick={loadAll}
          className="inline-flex items-center gap-1.5 rounded-xl border border-[#e6e3db] bg-white px-3.5 py-2 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]"
        >
          <RefreshCw className="h-3.5 w-3.5" /> 刷新状态
        </button>
      }
    >
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* 左侧：课前声纹采集棚 */}
        <section className="space-y-5 lg:col-span-7">
          <div className="overflow-hidden rounded-2xl border border-[#e6e3db] bg-white">
            {/* 顶部条 */}
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#efede6] px-6 py-4">
              <div>
                <div className="flex items-center gap-2">
                  <span className="text-sm font-bold text-[#18181b]">课前声纹录入棚</span>
                  <span className={`rounded-full px-2.5 py-0.5 text-[10px] font-bold ${
                    engineReady ? 'bg-[#ecfdf5] text-[#0d9488]' : 'bg-[#fef2f2] text-[#dc2626]'
                  }`}>
                    {engineReady ? '3D-Speaker 引擎就绪' : info?.engine?.error || '声纹引擎未加载'}
                  </span>
                </div>
                <p className="mt-0.5 text-xs text-[#64635e]">
                  绑定身份：<b>{user?.display_name}</b>（{user?.role_label} · @{user?.username}），注册一次即可跨全部课次自动生效。
                </p>
              </div>
              <select
                value={selectedMic}
                onChange={(e) => setSelectedMic(e.target.value)}
                className="max-w-48 rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-1.5 text-xs font-medium text-[#57534e] outline-none focus:border-[#d4522e]"
              >
                <option value="">系统默认麦克风</option>
                {mics.map((m) => (
                  <option key={m.deviceId} value={m.deviceId}>{m.label || '麦克风设备'}</option>
                ))}
              </select>
            </div>

            {/* 朗读提词卡 */}
            <div className="border-b border-[#efede6] bg-[#faf9f6] px-6 py-5">
              <div className="mb-2 flex items-center justify-between">
                <span className="text-[11px] font-bold tracking-wider text-[#78716c] uppercase">建议朗读示范稿（约 6–8 秒）</span>
                <button
                  type="button"
                  onClick={() => setPromptIdx((i) => i + 1)}
                  className="text-xs font-semibold text-[#d4522e] hover:underline"
                >
                  换一段朗读稿
                </button>
              </div>
              <p className="text-base font-medium leading-8 text-[#18181b]">
                “{currentPrompt}”
              </p>
            </div>

            {/* 深色曜石采集控制台 */}
            <div className="bg-[#121316] px-6 py-8 text-white">
              {/* 20 通道实时声学频谱 */}
              <div className="mx-auto flex h-24 max-w-md items-end justify-center gap-1.5">
                {bars.map((h, idx) => (
                  <div
                    key={idx}
                    className={`w-2 rounded-full transition-all duration-75 ${
                      mode === 'enrolling'
                        ? 'bg-gradient-to-t from-[#d4522e] to-[#fb923c]'
                        : mode === 'verifying'
                          ? 'bg-gradient-to-t from-[#0d9488] to-[#5eead4]'
                          : 'bg-white/15'
                    }`}
                    style={{ height: `${Math.max(10, Math.min(100, h))}%` }}
                  />
                ))}
              </div>

              <div className="mt-5 text-center">
                <div className="font-mono text-2xl font-extrabold tracking-tight tabular-nums">
                  {mode !== 'idle' ? `${elapsed.toFixed(1)}s` : submitting ? '正在提取 512 维声纹…' : profile ? '声纹已就绪' : '等待录入'}
                  {mode === 'enrolling' && <span className="text-sm font-normal text-[#a8a29e]"> / 10.0s</span>}
                  {mode === 'verifying' && <span className="text-sm font-normal text-[#a8a29e]"> / 4.0s</span>}
                </div>
                <p className="mt-1 text-xs text-[#a8a29e]">
                  {mode === 'enrolling'
                    ? '请以正常讲课音量朗读上方文段，满 3 秒可提前结束，10 秒自动完成'
                    : mode === 'verifying'
                      ? '请自然说一句话，系统将与当前绑定声纹做余弦相似度核验'
                      : '保持环境相对安静，距麦克风 20–30 厘米效果最佳'}
                </p>
              </div>

              {/* 采集操作按钮 */}
              <div className="mt-6 flex flex-wrap items-center justify-center gap-3">
                {mode === 'enrolling' ? (
                  <button
                    type="button"
                    disabled={elapsed < 2.2}
                    onClick={() => finishCapture('enrolling')}
                    className="inline-flex items-center gap-2 rounded-xl bg-[#d4522e] px-6 py-3 text-sm font-bold text-white shadow-lg shadow-[#d4522e]/30 hover:bg-[#b84221] disabled:opacity-40"
                  >
                    <Square className="h-4 w-4" /> 完成录入并绑定身份
                  </button>
                ) : mode === 'verifying' ? (
                  <button
                    type="button"
                    disabled={elapsed < 1.5}
                    onClick={() => finishCapture('verifying')}
                    className="inline-flex items-center gap-2 rounded-xl bg-[#0d9488] px-6 py-3 text-sm font-bold text-white hover:bg-[#0f766e] disabled:opacity-40"
                  >
                    <Square className="h-4 w-4" /> 立即比对核验
                  </button>
                ) : (
                  <>
                    <button
                      type="button"
                      disabled={!engineReady || submitting}
                      onClick={() => startCapture('enrolling')}
                      className="inline-flex items-center gap-2 rounded-xl bg-[#d4522e] px-6 py-3 text-sm font-bold text-white shadow-lg shadow-[#d4522e]/25 transition hover:bg-[#b84221] disabled:opacity-40"
                    >
                      {submitting ? <Loader2 className="h-4 w-4 animate-spin" /> : <Mic className="h-4 w-4" />}
                      {profile ? '重新录入并更新声纹' : '开始录入个人声纹'}
                    </button>
                    {profile && (
                      <button
                        type="button"
                        disabled={!engineReady || submitting}
                        onClick={() => startCapture('verifying')}
                        className="inline-flex items-center gap-2 rounded-xl border border-white/15 bg-white/10 px-5 py-3 text-sm font-bold text-white transition hover:bg-white/15 disabled:opacity-40"
                      >
                        <ShieldCheck className="h-4 w-4 text-[#5eead4]" /> 3 秒核验测试
                      </button>
                    )}
                  </>
                )}
              </div>
            </div>
          </div>

          {/* 核验结果回执卡 */}
          {verifyResult && (
            <div className={`flex items-start gap-3.5 rounded-2xl border p-5 ${
              verifyResult.matched
                ? 'border-[#99f6e4] bg-[#f0fdfa] text-[#115e59]'
                : 'border-[#fecaca] bg-[#fef2f2] text-[#991b1b]'
            }`}>
              {verifyResult.matched ? <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-[#0d9488]" /> : <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-[#dc2626]" />}
              <div className="flex-1">
                <div className="text-sm font-bold">{verifyResult.message}</div>
                <div className="mt-2.5 flex items-center gap-3">
                  <div className="h-2 flex-1 overflow-hidden rounded-full bg-black/10">
                    <div
                      className={`h-full rounded-full ${verifyResult.matched ? 'bg-[#0d9488]' : 'bg-[#dc2626]'}`}
                      style={{ width: `${verifyResult.percent}%` }}
                    />
                  </div>
                  <span className="font-mono text-xs font-extrabold tabular-nums">{verifyResult.percent}%</span>
                </div>
                <p className="mt-1.5 text-[11px] opacity-80">
                  核验阈值：{Math.round((verifyResult.threshold || 0.62) * 100)}%（余弦相似度 ≥ {verifyResult.threshold} 判定为本人）
                </p>
              </div>
            </div>
          )}
        </section>

        {/* 右侧：一人一纹身份护照 + 班级声纹目录 */}
        <aside className="space-y-5 lg:col-span-5">
          {/* 身份护照卡 */}
          <div className="rounded-2xl border border-[#e6e3db] bg-white p-6">
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-center gap-3">
                <div className={`flex h-11 w-11 items-center justify-center rounded-xl ${
                  profile ? 'bg-[#ecfdf5] text-[#0d9488]' : 'bg-[#fdf1ec] text-[#d4522e]'
                }`}>
                  <Fingerprint className="h-6 w-6" />
                </div>
                <div>
                  <h3 className="text-sm font-bold text-[#18181b]">个人声纹身份护照</h3>
                  <p className="text-xs text-[#64635e]">账号唯一绑定 · 一人一纹</p>
                </div>
              </div>
              {profile && (
                <button
                  type="button"
                  onClick={() => setConfirmDel(true)}
                  className="rounded-lg p-2 text-[#78716c] hover:bg-[#fef2f2] hover:text-[#dc2626]"
                  title="删除个人声纹"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              )}
            </div>

            {profile ? (
              <div className="mt-5 space-y-4">
                {/* 唯一 24 维特征指纹图 */}
                <div className="rounded-xl border border-[#efede6] bg-[#faf9f6] p-4">
                  <div className="mb-2 flex items-center justify-between text-[11px] font-semibold text-[#78716c]">
                    <span>512 维声纹特征指纹</span>
                    <span className="font-mono text-[#0d9488]">已持久化绑定</span>
                  </div>
                  <div className="flex h-12 items-end gap-1">
                    {(profile.fingerprint || []).map((v: number, idx: number) => (
                      <div
                        key={idx}
                        className="flex-1 rounded-sm bg-[#0d9488]/75"
                        style={{ height: `${Math.max(16, Math.min(100, Math.round(v * 1400)))}%` }}
                      />
                    ))}
                  </div>
                </div>

                <div className="grid grid-cols-3 gap-2.5 text-center">
                  <div className="rounded-xl border border-[#efede6] bg-[#faf9f6] p-3">
                    <div className="text-[11px] text-[#78716c]">采集时长</div>
                    <div className="mt-1 font-mono text-sm font-extrabold text-[#18181b]">{profile.duration_sec}s</div>
                  </div>
                  <div className="rounded-xl border border-[#efede6] bg-[#faf9f6] p-3">
                    <div className="text-[11px] text-[#78716c]">特征质量</div>
                    <div className="mt-1 font-mono text-sm font-extrabold text-[#0d9488]">{Math.round((profile.quality_score || 0.9) * 100)}%</div>
                  </div>
                  <div className="rounded-xl border border-[#efede6] bg-[#faf9f6] p-3">
                    <div className="text-[11px] text-[#78716c]">融合片段</div>
                    <div className="mt-1 font-mono text-sm font-extrabold text-[#18181b]">{profile.windows} 段</div>
                  </div>
                </div>

                <div className="flex items-center justify-between border-t border-[#efede6] pt-3 text-xs text-[#64635e]">
                  <span>最近更新：{fmtDateTime(profile.updated_at)}</span>
                  <span className="inline-flex items-center gap-1 font-bold text-[#0d9488]">
                    <Sparkles className="h-3.5 w-3.5" /> 开课自动生效
                  </span>
                </div>
              </div>
            ) : (
              <div className="mt-5 rounded-xl border border-dashed border-[#d6d3ca] bg-[#faf9f6] p-5 text-center">
                <AudioWaveform className="mx-auto h-8 w-8 text-[#a8a29e]" />
                <p className="mt-2 text-xs font-bold text-[#18181b]">尚未绑定个人声纹</p>
                <p className="mt-1 text-[11px] leading-relaxed text-[#78716c]">
                  {user?.role === 'teacher'
                    ? '建议老师在开课前完成 6–8 秒声纹注册。绑定后，所有课次将自动识别主讲老师声音并标注非老师插话，无需课上重复录入。'
                    : '学生也可绑定个人声纹，课堂发言时系统可更准确区分师生声纹身份。'}
                </p>
              </div>
            )}
          </div>

          {/* 身份声纹绑定名册 */}
          <div className="rounded-2xl border border-[#e6e3db] bg-white p-6">
            <div className="mb-3 flex items-center justify-between">
              <h3 className="inline-flex items-center gap-2 text-sm font-bold text-[#18181b]">
                <Users className="h-4 w-4 text-[#d4522e]" /> 身份声纹名册
              </h3>
              <span className="text-[11px] font-semibold text-[#78716c]">
                已注册 {directory.filter((d) => d.enrolled).length} / {directory.length}
              </span>
            </div>
            <div className="max-h-72 space-y-2 overflow-y-auto">
              {directory.map((d) => (
                <div key={d.user_id} className="flex items-center justify-between rounded-xl border border-[#efede6] bg-[#faf9f6] px-3.5 py-2.5 text-xs">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-bold text-[#18181b]">{d.display_name}</span>
                      <span className="rounded bg-[#efede6] px-1.5 py-0.5 text-[10px] font-semibold text-[#57534e]">{d.role_label}</span>
                    </div>
                    <div className="mt-0.5 text-[11px] text-[#78716c]">
                      @{d.username}{d.enrolled ? ` · 质量 ${Math.round(d.quality_score * 100)}%` : ''}
                    </div>
                  </div>
                  <span className={`rounded-full px-2.5 py-0.5 text-[10px] font-bold ${
                    d.enrolled ? 'bg-[#ecfdf5] text-[#0d9488]' : 'bg-[#efede6] text-[#78716c]'
                  }`}>
                    {d.enrolled ? '已绑定声纹' : '未注册'}
                  </span>
                </div>
              ))}
              {directory.length === 0 && <p className="py-6 text-center text-xs text-[#a8a29e]">暂无记录</p>}
            </div>
          </div>
        </aside>
      </div>

      <ConfirmDialog
        open={confirmDel}
        danger
        title="清除个人声纹"
        description="清除后，你的账号将不再自动启用课上声纹护航，随时可以重新录入。确认清除吗？"
        confirmLabel="确认清除"
        onConfirm={handleDelete}
        onCancel={() => setConfirmDel(false)}
      />

      {toast && (
        <div className={`fixed bottom-6 left-1/2 z-50 -translate-x-1/2 rounded-full px-5 py-2.5 text-xs font-bold text-white shadow-xl ${
          toast.ok ? 'bg-[#121316]' : 'bg-[#dc2626]'
        }`}>
          {toast.text}
        </div>
      )}
    </AppShell>
  );
}
