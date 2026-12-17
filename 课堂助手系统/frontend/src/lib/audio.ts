/**
 * 16kHz 单声道 Int16 PCM 实时音频引擎：
 * - 零扬声器啸叫回声（静音 GainNode 汇流）
 * - 支持实时音量 RMS 与 20 通道频谱波形回调
 * - 内置 PcmClipRecorder 供独立声纹中心注册与 1:1 核验使用
 */

function downsampleToInt16(input: Float32Array, inRate: number, outRate = 16000): Int16Array {
  const ratio = inRate / outRate;
  const outLen = Math.max(1, Math.floor(input.length / ratio));
  const out = new Int16Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const pos = i * ratio;
    const idx = Math.floor(pos);
    const frac = pos - idx;
    const a = input[idx] || 0;
    const b = input[Math.min(input.length - 1, idx + 1)] || a;
    const sample = Math.max(-1, Math.min(1, a + (b - a) * frac));
    out[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
  }
  return out;
}

export class PcmMicStreamer {
  private ctx: AudioContext | null = null;
  private stream: MediaStream | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private analyser: AnalyserNode | null = null;
  private proc: ScriptProcessorNode | null = null;
  private silentGain: GainNode | null = null;
  private running = false;
  public paused = false;

  get isRunning(): boolean {
    return this.running;
  }

  async start(
    onChunk: (pcm16: ArrayBuffer) => void,
    onLevel?: (rms: number, bars: number[]) => void,
    deviceId?: string
  ): Promise<{ sampleRate: number }> {
    if (this.running) return { sampleRate: this.ctx?.sampleRate || 48000 };
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error('当前环境不支持麦克风采集，请使用本机桌面端或 HTTPS 访问');
    }
    const constraints: MediaStreamConstraints = {
      audio: {
        deviceId: deviceId ? { exact: deviceId } : undefined,
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: false,
        autoGainControl: false,
      },
    };
    this.stream = await navigator.mediaDevices.getUserMedia(constraints);
    this.ctx = new AudioContext();
    if (this.ctx.state === 'suspended') {
      await this.ctx.resume();
    }
    const inRate = this.ctx.sampleRate;
    this.source = this.ctx.createMediaStreamSource(this.stream);
    this.analyser = this.ctx.createAnalyser();
    this.analyser.fftSize = 64;
    this.analyser.smoothingTimeConstant = 0.65;
    const freqBins = new Uint8Array(this.analyser.frequencyBinCount);

    this.proc = this.ctx.createScriptProcessor(4096, 1, 1);
    this.silentGain = this.ctx.createGain();
    this.silentGain.gain.value = 0;

    this.proc.onaudioprocess = (ev) => {
      if (!this.running || this.paused) return;
      const input = ev.inputBuffer.getChannelData(0);
      if (onLevel) {
        let sum = 0;
        for (let i = 0; i < input.length; i++) sum += input[i] * input[i];
        const rms = Math.sqrt(sum / Math.max(1, input.length));
        this.analyser?.getByteFrequencyData(freqBins);
        const bars: number[] = [];
        for (let b = 0; b < 20; b++) {
          const val = freqBins[Math.min(freqBins.length - 1, b)] || 0;
          bars.push(Math.max(8, Math.round((val / 255) * 100)));
        }
        onLevel(rms, bars);
      }
      const out = downsampleToInt16(input, inRate, 16000);
      onChunk(out.buffer as ArrayBuffer);
    };

    this.source.connect(this.analyser);
    this.analyser.connect(this.proc);
    this.proc.connect(this.silentGain);
    this.silentGain.connect(this.ctx.destination);
    this.running = true;
    this.paused = false;
    return { sampleRate: inRate };
  }

  stop(): void {
    this.running = false;
    this.paused = false;
    try { this.proc?.disconnect(); } catch {}
    try { this.analyser?.disconnect(); } catch {}
    try { this.silentGain?.disconnect(); } catch {}
    try { this.source?.disconnect(); } catch {}
    try { this.stream?.getTracks().forEach((t) => t.stop()); } catch {}
    try { this.ctx?.close(); } catch {}
    this.proc = null;
    this.analyser = null;
    this.silentGain = null;
    this.source = null;
    this.stream = null;
    this.ctx = null;
  }
}

/** 采集固定或手动起止的 16kHz Int16 PCM 片段，用于声纹中心注册与 1:1 核验。 */
export class PcmClipRecorder {
  private streamer = new PcmMicStreamer();
  private chunks: ArrayBuffer[] = [];

  async start(onLevel?: (rms: number, bars: number[]) => void, deviceId?: string): Promise<void> {
    this.chunks = [];
    await this.streamer.start((buf) => {
      this.chunks.push(buf.slice(0));
    }, onLevel, deviceId);
  }

  stop(): Uint8Array {
    this.streamer.stop();
    const total = this.chunks.reduce((acc, c) => acc + c.byteLength, 0);
    const merged = new Uint8Array(total);
    let offset = 0;
    for (const c of this.chunks) {
      merged.set(new Uint8Array(c), offset);
      offset += c.byteLength;
    }
    this.chunks = [];
    return merged;
  }

  abort(): void {
    this.streamer.stop();
    this.chunks = [];
  }
}

export async function listMicDevices(): Promise<MediaDeviceInfo[]> {
  if (!navigator.mediaDevices?.enumerateDevices) return [];
  const all = await navigator.mediaDevices.enumerateDevices();
  return all.filter((d) => d.kind === 'audioinput');
}
