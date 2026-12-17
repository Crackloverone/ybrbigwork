import { useEffect, useState } from 'react';
import { CheckCircle2, AlertCircle, Loader2 } from 'lucide-react';
import { api } from '../lib/api';
import { Modal } from './Modal';

interface Props {
  open: boolean;
  onClose: () => void;
  onSaved?: () => void;
}

export function ModelConfigModal({ open, onClose, onSaved }: Props) {
  const [mode, setMode] = useState<'auto' | 'ollama' | 'api'>('auto');
  const [ollamaUrl, setOllamaUrl] = useState('http://127.0.0.1:11434');
  const [ollamaModel, setOllamaModel] = useState('qwen2.5:7b');
  const [ollamaModels, setOllamaModels] = useState<string[]>([]);
  const [ollamaOk, setOllamaOk] = useState(false);
  const [baseUrl, setBaseUrl] = useState('');
  const [model, setModel] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [keySet, setKeySet] = useState(false);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    if (!open) return;
    setMsg(null);
    api('/api/llm/config')
      .then((d) => {
        setMode(d.mode || 'auto');
        setOllamaUrl(d.ollama_url || 'http://127.0.0.1:11434');
        setOllamaModel(d.ollama_model || 'qwen2.5:7b');
        setOllamaModels(d.ollama_models || []);
        setOllamaOk(!!d.ollama_reachable);
        setBaseUrl(d.base_url || '');
        setModel(d.model || '');
        setKeySet(!!d.key_set);
        setApiKey('');
      })
      .catch((e) => setMsg({ ok: false, text: e.message }));
  }, [open]);

  const handleTest = async () => {
    setTesting(true);
    setMsg(null);
    try {
      const r = await api('/api/llm/test', {
        method: 'POST',
        json: { mode, ollama_url: ollamaUrl, ollama_model: ollamaModel, base_url: baseUrl, model, api_key: apiKey },
      });
      setMsg({
        ok: !!r.ok,
        text: r.ok ? `连接成功：${r.engine}${r.latency_ms ? ` (${r.latency_ms}ms)` : ''}` : r.error || '连接失败',
      });
    } catch (e: any) {
      setMsg({ ok: false, text: e.message });
    } finally {
      setTesting(false);
    }
  };

  const handleSave = async () => {
    setSaving(true);
    setMsg(null);
    try {
      await api('/api/llm/config', {
        method: 'POST',
        json: { mode, ollama_url: ollamaUrl, ollama_model: ollamaModel, base_url: baseUrl, model, api_key: apiKey },
      });
      onSaved?.();
      onClose();
    } catch (e: any) {
      setMsg({ ok: false, text: e.message });
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="AI 大模型引擎网关"
      subtitle="用于知识库语义淬炼、课后重点摘要、交互式思维导图与作业书面润色"
      footer={
        <>
          <button
            type="button"
            onClick={handleTest}
            disabled={testing}
            className="inline-flex items-center gap-1.5 rounded-xl border border-[#e6e3db] bg-white px-4 py-2 text-xs font-semibold text-[#18181b] hover:bg-[#f6f5f0] disabled:opacity-50"
          >
            {testing && <Loader2 className="h-3.5 w-3.5 animate-spin" />} 测试连通性
          </button>
          <button type="button" onClick={onClose} className="rounded-xl px-4 py-2 text-xs font-semibold text-[#78716c] hover:bg-[#efede6]">
            取消
          </button>
          <button
            type="button"
            onClick={handleSave}
            disabled={saving}
            className="inline-flex items-center gap-1.5 rounded-xl bg-[#d4522e] px-4 py-2 text-xs font-bold text-white hover:bg-[#b84221] disabled:opacity-50"
          >
            {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />} 保存配置
          </button>
        </>
      }
    >
      <div className="space-y-4">
        <div>
          <label className="mb-1.5 block text-xs font-bold text-[#57534e]">路由策略</label>
          <div className="grid grid-cols-3 gap-2">
            {([
              ['auto', '自动优先本地'],
              ['ollama', '仅本地 Ollama'],
              ['api', '仅远程 API'],
            ] as const).map(([v, lbl]) => (
              <button
                key={v}
                type="button"
                onClick={() => setMode(v)}
                className={`rounded-xl border px-3 py-2 text-xs font-bold transition ${
                  mode === v
                    ? 'border-[#d4522e] bg-[#fdf1ec] text-[#b84221]'
                    : 'border-[#e6e3db] bg-white text-[#57534e] hover:bg-[#faf9f6]'
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>
        </div>

        {mode !== 'api' && (
          <div className="rounded-xl border border-[#e6e3db] bg-[#faf9f6] p-4">
            <div className="mb-2.5 flex items-center justify-between">
              <span className="text-xs font-bold text-[#18181b]">本机 Ollama</span>
              <span className={`rounded-full px-2.5 py-0.5 text-[11px] font-bold ${ollamaOk ? 'bg-[#ecfdf5] text-[#0d9488]' : 'bg-[#fffbeb] text-[#b45309]'}`}>
                {ollamaOk ? '本地服务在线' : '未检测到本地服务'}
              </span>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-[11px] font-medium text-[#78716c]">服务地址</label>
                <input value={ollamaUrl} onChange={(e) => setOllamaUrl(e.target.value)} className="w-full rounded-lg border border-[#e6e3db] bg-white px-3 py-1.5 text-xs outline-none focus:border-[#d4522e]" />
              </div>
              <div>
                <label className="mb-1 block text-[11px] font-medium text-[#78716c]">模型名称</label>
                <input list="ollama-list" value={ollamaModel} onChange={(e) => setOllamaModel(e.target.value)} className="w-full rounded-lg border border-[#e6e3db] bg-white px-3 py-1.5 text-xs outline-none focus:border-[#d4522e]" />
                <datalist id="ollama-list">
                  {ollamaModels.map((m) => <option key={m} value={m} />)}
                </datalist>
              </div>
            </div>
          </div>
        )}

        {mode !== 'ollama' && (
          <div className="space-y-3 rounded-xl border border-[#e6e3db] bg-[#faf9f6] p-4">
            <div className="text-xs font-bold text-[#18181b]">OpenAI 兼容远程 API（DeepSeek / 通义千问 / OpenAI）</div>
            <div>
              <label className="mb-1 block text-[11px] font-medium text-[#78716c]">Base URL</label>
              <input
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                placeholder="https://api.deepseek.com 或 https://dashscope.aliyuncs.com/compatible-mode/v1"
                className="w-full rounded-lg border border-[#e6e3db] bg-white px-3 py-1.5 text-xs outline-none focus:border-[#d4522e]"
              />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-[11px] font-medium text-[#78716c]">模型名</label>
                <input value={model} onChange={(e) => setModel(e.target.value)} placeholder="deepseek-chat / qwen-plus" className="w-full rounded-lg border border-[#e6e3db] bg-white px-3 py-1.5 text-xs outline-none focus:border-[#d4522e]" />
              </div>
              <div>
                <label className="mb-1 block text-[11px] font-medium text-[#78716c]">API Key {keySet ? '（已保存）' : ''}</label>
                <input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder={keySet ? '留空保持不变' : 'sk-...'} className="w-full rounded-lg border border-[#e6e3db] bg-white px-3 py-1.5 text-xs outline-none focus:border-[#d4522e]" />
              </div>
            </div>
          </div>
        )}

        {msg && (
          <div className={`flex items-center gap-2 rounded-xl px-3.5 py-2.5 text-xs font-semibold ${msg.ok ? 'bg-[#ecfdf5] text-[#0f766e]' : 'bg-[#fef2f2] text-[#dc2626]'}`}>
            {msg.ok ? <CheckCircle2 className="h-4 w-4 shrink-0" /> : <AlertCircle className="h-4 w-4 shrink-0" />}
            <span>{msg.text}</span>
          </div>
        )}
      </div>
    </Modal>
  );
}
