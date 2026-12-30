import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';

import { FRAME_SAMPLES, FrameCutter, floatToPcm16, parseWav } from '../js/audio/pcm.js';
import { Resampler } from '../js/audio/resampler.js';
import { randomSource, rms, sine, wav } from './helpers.mjs';

/** Feed audio the way the browser does: in blocks of 128 samples. */
function resample(input, from, to, block = 128) {
  const resampler = new Resampler(from, to);
  const output = [];
  for (let i = 0; i < input.length; i += block) {
    output.push(...resampler.process(input.subarray(i, i + block)));
  }
  return Float32Array.from(output);
}

const middle = (samples) => samples.subarray(samples.length * 0.2, samples.length * 0.8);

describe('Resampler', () => {
  for (const rate of [8000, 16000, 22050, 32000, 44100, 48000, 96000]) {
    test(`keeps speech frequencies intact from ${rate} Hz`, () => {
      const output = resample(sine(1000, rate, 1), rate, 16000);
      assert.ok(Math.abs(output.length - 16000) <= 100, `got ${output.length} samples`);
      const expected = sine(1000, 16000, 1);
      const error = middle(output).map((value, i) => value - middle(expected.subarray(0, output.length))[i]);
      assert.ok(rms(error) < 0.005, `error ${rms(error)}`);
    });
  }

  for (const rate of [44100, 48000]) {
    test(`removes what 16 kHz cannot represent from ${rate} Hz instead of folding it back`, () => {
      for (const frequency of [8500, 9000, 12000, 15000, 20000]) {
        const output = middle(resample(sine(frequency, rate, 0.5), rate, 16000));
        const attenuation = 20 * Math.log10(rms(output) / rms(sine(frequency, rate, 0.5)));
        assert.ok(attenuation < -60, `${frequency} Hz only reduced by ${attenuation} dB`);
      }
    });
  }

  test('gives the same result whatever the block size', () => {
    const random = randomSource(7);
    const input = Float32Array.from({ length: 5000 }, () => 0.3 * random());
    assert.deepEqual(resample(input, 44100, 16000, 128), resample(input, 44100, 16000, 4999));
  });
});

describe('PCM', () => {
  test('clips instead of wrapping around', () => {
    assert.deepEqual([...floatToPcm16([0, 1, -1, 1.7, -3, 0.5])], [0, 32767, -32768, 32767, -32768, 16384]);
  });

  test('cuts any block sizes into whole 20 ms frames without losing samples', () => {
    const received = [];
    const cutter = new FrameCutter(FRAME_SAMPLES, (frame) => received.push(frame));
    const input = Float32Array.from({ length: 1000 }, (_, i) => i / 32767);
    for (let i = 0; i < input.length; i += 43) cutter.push(input.subarray(i, i + 43));
    assert.equal(received.length, 3);
    assert.ok(received.every((frame) => frame.length === 320));
    assert.deepEqual(received.flatMap((frame) => [...frame]), Array.from({ length: 960 }, (_, i) => i));
  });
});

describe('parseWav', () => {
  test('reads back what was written', () => {
    const { sampleRate, samples } = parseWav(wav(sine(440, 22050, 0.1), 22050));
    assert.equal(sampleRate, 22050);
    assert.equal(samples.length, 2205);
    assert.ok(Math.abs(rms(samples) - 0.5 / Math.SQRT2) < 0.01);
  });

  test('mixes stereo down to mono', () => {
    const { samples } = parseWav(wav(Int16Array.from([100, 300, -200, -400]), 16000, { channels: 2 }));
    assert.deepEqual([...samples], [200 / 32768, -300 / 32768]);
  });

  test('accepts streaming headers with a zero or oversized length', () => {
    const pcm = Int16Array.from([1, 2, 3]);
    for (const declaredBytes of [0, 0xffffffff]) {
      assert.equal(parseWav(wav(pcm, 16000, { declaredBytes })).samples.length, 3);
    }
  });

  test('refuses other content', () => {
    assert.throws(() => parseWav(new TextEncoder().encode('[TTS:default] hello there').buffer), /Not a WAV/);
    assert.throws(() => parseWav(new ArrayBuffer(2)), /Not a WAV/);
    assert.throws(() => parseWav(wav(Int16Array.of(1), 16000, { bits: 24 })), /16-bit/);
  });

  test('reads a real recording from the repository', () => {
    const file = readFileSync(new URL('../../telugu_input.wav', import.meta.url));
    const { sampleRate, samples } = parseWav(file.buffer.slice(file.byteOffset, file.byteOffset + file.length));
    assert.ok(sampleRate >= 8000 && samples.length > sampleRate / 2 && rms(samples) > 0.001);
  });
});
