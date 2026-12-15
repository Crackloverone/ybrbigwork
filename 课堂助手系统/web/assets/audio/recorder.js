// 浏览器麦克风 -> 48k 采集 -> AudioWorklet 重采样 -> 16k 单声道 PCM -> onChunk(ArrayBuffer)
// 采集这一层能出的问题，比模型多得多：设备选错、被系统降噪吃掉尾音、
// 采样率漂移、丢块、上课中途换设备。所以这里把"设备、开关、电平、丢块、采样率"都暴露出来。

const MIC_DEFAULTS = {
  deviceId: '',
  echoCancellation: true,   // 教室外放会串音，默认开
  noiseSuppression: false,  // 默认关：浏览器降噪会把"的、了"这种尾音削掉，反而伤识别
  autoGainControl: false,   // 默认关：AGC 会让小声变大、大声变小，能量 VAD 会失真
  gain: 1.0,
  sampleRate: 48000,        // 固定 48k 采集：教室声卡基本都是 48k，避免浏览器偷偷换到 44.1k
};

async function listMics() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) return [];
  const all = await navigator.mediaDevices.enumerateDevices();
  return all.filter((d) => d.kind === 'audioinput').map((d, i) => ({
    id: d.deviceId,
    label: d.label || `麦克风 ${i + 1}`,
  }));
}

// 中途插拔耳机 / 换 USB 麦：不掉线但会很安静，必须能被告知
function watchDevices(cb) {
  if (!navigator.mediaDevices || typeof cb !== 'function') return () => {};
  const handler = () => cb();
  navigator.mediaDevices.addEventListener('devicechange', handler);
  return () => navigator.mediaDevices.removeEventListener('devicechange', handler);
}

// 浏览器把麦克风音频降采样到 16k，并按 100ms 切块。
async function createMic(onChunk, opts = {}) {
  const cfg = Object.assign({}, MIC_DEFAULTS, opts);
  const constraints = {
    audio: {
      channelCount: 1,
      deviceId: cfg.deviceId ? { exact: cfg.deviceId } : undefined,
      echoCancellation: !!cfg.echoCancellation,
      noiseSuppression: !!cfg.noiseSuppression,
      autoGainControl: !!cfg.autoGainControl,
      sampleRate: Number(cfg.sampleRate) || 48000,
    },
  };

  const stream = await navigator.mediaDevices.getUserMedia(constraints);
  const track = stream.getAudioTracks()[0] || null;
  const settings = track && track.getSettings ? track.getSettings() : {};

  let ctx;
  try {
    ctx = new AudioContext({ sampleRate: Number(cfg.sampleRate) || 48000, latencyHint: 'interactive' });
  } catch (e) {
    ctx = new AudioContext();
  }
  let node;
  let usingWorklet = false;

  try {
    await ctx.audioWorklet.addModule('/assets/audio/pcm-worklet.js');
    node = new AudioWorkletNode(ctx, 'pcm16');
    usingWorklet = true;
  } catch (err) {
    node = ctx.createScriptProcessor(2048, 1, 1);
  }

  const src = ctx.createMediaStreamSource(stream);
  const gainNode = ctx.createGain();
  gainNode.gain.value = Number(cfg.gain) || 1.0;
  const sink = ctx.createGain();
  sink.gain.value = 0;

  const stats = { chunks: 0, bytes: 0, expect: 0, started: performance.now(), level: 0, peak: 0 };
  const captureRate = Number(ctx.sampleRate) || 0;

  function onBuffer(buf) {
    stats.chunks += 1;
    stats.bytes += buf.byteLength;
    // 100ms 一块，按实际时长算应该收到多少块：差太多说明浏览器在丢音频
    stats.expect = Math.max(stats.expect, Math.floor((performance.now() - stats.started) / 100));
    if (typeof cfg.onLevel === 'function') {
      const view = new Int16Array(buf);
      let sum = 0, peak = 0;
      for (let i = 0; i < view.length; i += 4) {
        const v = view[i] / 32768;
        sum += v * v;
        if (Math.abs(v) > peak) peak = Math.abs(v);
      }
      stats.level = Math.min(1, Math.sqrt(sum / Math.max(1, view.length / 4)) * 6);
      stats.peak = peak;
      cfg.onLevel(stats.level, peak);
    }
    onChunk(buf);
  }

  if (usingWorklet) {
    node.port.onmessage = (e) => onBuffer(e.data);
  } else {
    const ratio = ctx.sampleRate / 16000;
    let pos = 0;
    const buf = [];
    node.onaudioprocess = (e) => {
      const ch = e.inputBuffer.getChannelData(0);
      while (pos < ch.length) {
        const i = Math.floor(pos);
        const j = Math.min(i + 1, ch.length - 1);
        const f = pos - i;
        buf.push(ch[i] * (1 - f) + ch[j] * f);
        pos += ratio;
      }
      pos -= ch.length;
      while (buf.length >= 1600) {
        const part = buf.splice(0, 1600);
        const i16 = new Int16Array(1600);
        for (let k = 0; k < 1600; k++) {
          const v = Math.max(-1, Math.min(1, part[k]));
          i16[k] = v < 0 ? v * 0x8000 : v * 0x7fff;
        }
        onBuffer(i16.buffer);
      }
    };
  }

  src.connect(gainNode);
  gainNode.connect(node);
  node.connect(sink);
  sink.connect(ctx.destination);

  return {
    ctx,
    settings,
    sampleRate: ctx.sampleRate,
    deviceLabel: (track && track.label) || '',
    stats() {
      const drops = Math.max(0, stats.expect - stats.chunks);
      const secs = (performance.now() - stats.started) / 1000;
      return {
        chunks: stats.chunks,
        seconds: +secs.toFixed(1),
        dropped: drops,
        dropRate: +(drops / Math.max(1, secs / 0.1)).toFixed(4),
        level: +stats.level.toFixed(3),
        peak: +stats.peak.toFixed(3),
        device: (track && track.label) || '',
        captureRate,
        rateOk: captureRate >= 44000 && captureRate <= 96000,
      };
    },
    setGain(v) { gainNode.gain.value = Number(v) || 1.0; },
    close() {
      try { stream.getTracks().forEach((t) => t.stop()); } catch (e) {}
      try { ctx.close(); } catch (e) {}
    },
  };
}

// 收固定时长的音频（校准、声纹注册都用它），返回 PCM + 采集健康度
async function capture(seconds = 3, opts = {}) {
  const chunks = [];
  let peakLevel = 0;
  const mic = await createMic((buf) => chunks.push(new Int16Array(buf)), Object.assign({}, opts, {
    onLevel: (level) => { if (level > peakLevel) peakLevel = level; },
  }));
  let st = {};
  try {
    await new Promise((r) => setTimeout(r, Math.max(0.5, seconds) * 1000));
    st = mic.stats();
  } finally {
    mic.close();
  }
  const total = chunks.reduce((n, c) => n + c.length, 0);
  const all = new Int16Array(total);
  let off = 0;
  chunks.forEach((c) => { all.set(c, off); off += c.length; });
  return Object.assign({}, st, {
    buffer: all.buffer, seconds: total / 16000, peakLevel,
  });
}

// 3 秒快检：收一段音频，算出电平，再把 PCM 交给后端做信噪比/削波分析
async function probeMic(seconds = 3, opts = {}) {
  return capture(seconds, opts);
}

// 统一：按住说话时按需创建，松开释放
class HoldTalk {
  constructor(onChunk, opts = {}) {
    this.onChunk = onChunk;
    this.opts = opts;
    this.mic = null;
    this.active = false;
  }
  async start() {
    if (this.active) return;
    this.mic = await createMic(this.onChunk, this.opts);
    this.active = true;
  }
  stop() {
    if (this.mic) this.mic.close();
    this.mic = null;
    this.active = false;
  }
}

window.createMic = createMic;
window.HoldTalk = HoldTalk;
window.MicKit = { list: listMics, probe: probeMic, capture, watch: watchDevices, defaults: MIC_DEFAULTS };
