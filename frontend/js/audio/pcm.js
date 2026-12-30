/** PCM and WAV helpers shared by capture (audio worklet), playback and tests. */

export const SPEECH_RATE = 16000;
export const FRAME_MS = 20;
export const FRAME_SAMPLES = (SPEECH_RATE * FRAME_MS) / 1000;

/** Convert float samples in [-1, 1] to signed 16-bit, clipping anything louder. */
export function floatToPcm16(samples) {
  const pcm = new Int16Array(samples.length);
  for (let i = 0; i < samples.length; i += 1) {
    const clipped = Math.max(-1, Math.min(1, samples[i]));
    pcm[i] = Math.round(clipped < 0 ? clipped * 32768 : clipped * 32767);
  }
  return pcm;
}

/** Cuts a stream of float samples into fixed-size 16-bit frames. */
export class FrameCutter {
  constructor(frameSamples, onFrame) {
    this.pending = new Float32Array(frameSamples);
    this.filled = 0;
    this.onFrame = onFrame;
  }

  push(samples) {
    let offset = 0;
    while (offset < samples.length) {
      const take = Math.min(this.pending.length - this.filled, samples.length - offset);
      this.pending.set(samples.subarray(offset, offset + take), this.filled);
      this.filled += take;
      offset += take;
      if (this.filled === this.pending.length) {
        this.onFrame(floatToPcm16(this.pending));
        this.filled = 0;
      }
    }
  }
}

const ascii = (view, offset) =>
  String.fromCharCode(...[0, 1, 2, 3].map((i) => view.getUint8(offset + i)));

/**
 * Read a 16-bit PCM WAV file into mono float samples.
 * Tolerates streaming headers whose data size is zero or larger than the file.
 * @param {ArrayBuffer} buffer
 * @returns {{sampleRate: number, samples: Float32Array}}
 */
export function parseWav(buffer) {
  const view = new DataView(buffer);
  if (buffer.byteLength < 12 || ascii(view, 0) !== 'RIFF' || ascii(view, 8) !== 'WAVE') {
    throw new Error('Not a WAV file');
  }
  let format = null;
  let offset = 12;
  while (offset + 8 <= buffer.byteLength) {
    const id = ascii(view, offset);
    const size = view.getUint32(offset + 4, true);
    const body = offset + 8;
    if (id === 'fmt ') {
      format = {
        encoding: view.getUint16(body, true),
        channels: view.getUint16(body + 2, true),
        sampleRate: view.getUint32(body + 4, true),
        bits: view.getUint16(body + 14, true),
      };
    } else if (id === 'data') {
      if (!format) throw new Error('WAV data comes before its format');
      const available = buffer.byteLength - body;
      const bytes = size === 0 ? available : Math.min(size, available);
      return { sampleRate: format.sampleRate, samples: readPcm16(view, body, bytes, format) };
    }
    offset = body + size + (size % 2);
  }
  throw new Error('WAV file has no audio data');
}

function readPcm16(view, start, bytes, { encoding, channels, bits }) {
  // 0xFFFE is "extensible", which still means plain PCM at 16 bits.
  if ((encoding !== 1 && encoding !== 0xfffe) || bits !== 16 || channels < 1) {
    throw new Error('Only 16-bit PCM WAV is supported');
  }
  const samples = new Float32Array(Math.floor(bytes / (2 * channels)));
  for (let i = 0; i < samples.length; i += 1) {
    let sum = 0;
    for (let c = 0; c < channels; c += 1) sum += view.getInt16(start + 2 * (i * channels + c), true);
    samples[i] = sum / channels / 32768;
  }
  return samples;
}
