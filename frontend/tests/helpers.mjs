import { FRAME_SAMPLES, SPEECH_RATE, floatToPcm16 } from '../js/audio/pcm.js';

/** Deterministic noise, so a failing test fails every time. */
export function randomSource(seed = 1) {
  let state = seed;
  return () => {
    state = (state * 1664525 + 1013904223) >>> 0;
    return state / 2 ** 31 - 1;
  };
}

export function sine(frequency, rate, seconds, amplitude = 0.5) {
  return Float32Array.from({ length: Math.round(rate * seconds) }, (_, i) =>
    amplitude * Math.sin((2 * Math.PI * frequency * i) / rate),
  );
}

export const rms = (samples) =>
  Math.sqrt(samples.reduce((sum, value) => sum + value * value, 0) / samples.length);

/** `ms` of 20 ms frames: a 200 Hz voice-like tone at `voice` amplitude over `noise`. */
export function frames(ms, { voice = 0, noise = 0.001, random = randomSource() } = {}) {
  return Array.from({ length: ms / 20 }, (_, frame) =>
    floatToPcm16(
      Float32Array.from({ length: FRAME_SAMPLES }, (_, i) => {
        const time = (frame * FRAME_SAMPLES + i) / SPEECH_RATE;
        return voice * Math.sin(2 * Math.PI * 200 * time) + noise * random();
      }),
    ),
  );
}

/** A 16-bit PCM WAV file. `declaredBytes` overrides the size written in the header. */
export function wav(samples, sampleRate, { channels = 1, declaredBytes, bits = 16 } = {}) {
  const pcm = samples instanceof Int16Array ? samples : floatToPcm16(samples);
  const buffer = new ArrayBuffer(44 + pcm.byteLength);
  const view = new DataView(buffer);
  const text = (offset, value) =>
    [...value].forEach((letter, i) => view.setUint8(offset + i, letter.charCodeAt(0)));
  text(0, 'RIFF');
  view.setUint32(4, 36 + pcm.byteLength, true);
  text(8, 'WAVEfmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, channels, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * channels * 2, true);
  view.setUint16(32, channels * 2, true);
  view.setUint16(34, bits, true);
  text(36, 'data');
  view.setUint32(40, declaredBytes ?? pcm.byteLength, true);
  pcm.forEach((value, i) => view.setInt16(44 + i * 2, value, true));
  return buffer;
}
