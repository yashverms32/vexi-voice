import { Resampler } from "./resampler.js";

class Capture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.resampler = new Resampler(sampleRate);
    this.turn = 0;
    this.frame = new Int16Array(512);
    this.used = 0;
    this.port.onmessage = ({ data }) => {
      this.turn = data;
      this.used = 0;
      this.resampler.reset();
    };
  }
  process(inputs) {
    if (!this.turn || !inputs[0]?.[0]) return true;
    for (const sample of this.resampler.push(inputs[0][0])) {
      this.frame[this.used++] = Math.round(Math.max(-1, Math.min(1, sample)) * 32767);
      if (this.used === 512) {
        this.port.postMessage({ turn: this.turn, frame: this.frame }, [this.frame.buffer]);
        this.frame = new Int16Array(512);
        this.used = 0;
      }
    }
    return true;
  }
}
registerProcessor("capture", Capture);
