// 把麦克风音频降采样成 16k / 单声道 / 16bit，每 100ms 推一块给主线程。
class Pcm16Worklet extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;
    this.pos = 0;
    this.buf = [];
    this.target = 1600; // 100ms @16k
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;

    let pos = this.pos;
    while (pos < ch.length) {
      const i = Math.floor(pos);
      const j = Math.min(i + 1, ch.length - 1);
      const frac = pos - i;
      const s = ch[i] * (1 - frac) + ch[j] * frac;
      this.buf.push(s);
      pos += this.ratio;
    }
    this.pos = pos - ch.length;
    if (this.pos < 0) this.pos = 0;

    while (this.buf.length >= this.target) {
      const f = this.buf.splice(0, this.target);
      const i16 = new Int16Array(this.target);
      for (let k = 0; k < this.target; k++) {
        const v = Math.max(-1, Math.min(1, f[k]));
        i16[k] = v < 0 ? v * 0x8000 : v * 0x7fff;
      }
      this.port.postMessage(i16.buffer, [i16.buffer]);
    }
    return true;
  }
}

registerProcessor('pcm16', Pcm16Worklet);
