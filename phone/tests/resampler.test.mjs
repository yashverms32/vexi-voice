import { test } from "node:test";
import assert from "node:assert/strict";
import { Resampler } from "../web/resampler.js";

test("resamples streaming 44.1 and 48 kHz with low-pass filtering", () => {
  for (const rate of [44100, 48000]) {
    function generate(frequency) {
      const resampler = new Resampler(rate);
      const output = [];
      for (let start = 0; start < rate; start += 128) {
        const input = Float32Array.from({length: Math.min(128, rate - start)},
          (_, i) => Math.sin(2 * Math.PI * frequency * (start + i) / rate));
        output.push(...resampler.push(input));
      }
      assert.ok(Math.abs(output.length - 16000) < 20);
      return Math.sqrt(output.slice(100).reduce((sum, sample) => sum + sample * sample, 0) / (output.length - 100));
    }
    assert.ok(generate(1000) > 0.65);
    assert.ok(generate(12000) < 0.02);
  }
});
