// A windowed sinc low-pass filter prevents frequencies above 8 kHz from aliasing.
export class Resampler {
  constructor(rate) {
    this.step = rate / 16000;
    this.radius = 32;
    this.phases = 128;
    this.filters = [];
    const cutoff = Math.min(1, 16000 / rate) * 0.9;
    for (let phase = 0; phase < this.phases; phase++) {
      const weights = [];
      for (let i = -this.radius + 1; i <= this.radius; i++) {
        const x = i - phase / this.phases;
        const sinc = x === 0 ? cutoff : Math.sin(Math.PI * cutoff * x) / (Math.PI * x);
        weights.push(sinc * (0.5 + 0.5 * Math.cos(Math.PI * x / this.radius)));
      }
      const sum = weights.reduce((a, b) => a + b, 0);
      this.filters.push(weights.map(w => w / sum));
    }
    this.reset();
  }
  reset() {
    this.samples = Array(this.radius).fill(0);
    this.position = this.radius;
  }
  push(input) {
    for (const sample of input) this.samples.push(sample);
    const output = [];
    while (Math.floor(this.position) + this.radius < this.samples.length) {
      const center = Math.floor(this.position);
      const phase = Math.floor((this.position - center) * this.phases);
      const weights = this.filters[phase];
      let sample = 0;
      for (let i = 0; i < weights.length; i++) {
        sample += weights[i] * this.samples[center - this.radius + 1 + i];
      }
      output.push(sample);
      this.position += this.step;
    }
    const used = Math.max(0, Math.floor(this.position) - this.radius);
    this.samples = this.samples.slice(used);
    this.position -= used;
    return output;
  }
}
