/**
 * Streaming sample-rate converter: a windowed-sinc low-pass filter evaluated at exact
 * rational positions, so 48 kHz and 44.1 kHz microphones both reach 16 kHz without aliasing.
 */

const gcd = (a, b) => (b === 0 ? a : gcd(b, a % b));

export class Resampler {
  /**
   * @param {number} inputRate samples per second coming in
   * @param {number} outputRate samples per second going out
   */
  constructor(inputRate, outputRate, { zeroCrossings = 24, rolloff = 0.9 } = {}) {
    const from = Math.round(inputRate);
    const to = Math.round(outputRate);
    const divisor = gcd(from, to);
    this.up = to / divisor;
    this.down = from / divisor;

    // Cut off slightly below the lower Nyquist frequency, in cycles per input sample.
    const cutoff = 0.5 * Math.min(1, to / from) * rolloff;
    this.half = Math.ceil(zeroCrossings / (2 * cutoff));
    this.taps = 2 * this.half;
    this.kernels = Array.from({ length: this.up }, (_, phase) =>
      sincKernel(this.half, cutoff, phase / this.up),
    );

    // Start with silence so the first output sample lines up with the first input sample.
    this.buffer = new Float32Array(this.taps + 2048);
    this.length = this.half - 1;
    this.phase = 0;
    this.output = new Float32Array(1024);
  }

  /**
   * Feed samples in, get converted samples out.
   * The returned view is overwritten by the next call; copy it to keep it.
   * @param {Float32Array} input
   * @returns {Float32Array}
   */
  process(input) {
    this.#append(input);
    const { up, down, half, taps, buffer } = this;
    const most = Math.ceil((input.length * up) / down) + 1;
    if (this.output.length < most) this.output = new Float32Array(most * 2);

    let position = half - 1;
    let produced = 0;
    while (position + half < this.length) {
      const kernel = this.kernels[this.phase];
      const first = position - half + 1;
      let sum = 0;
      for (let k = 0; k < taps; k += 1) sum += buffer[first + k] * kernel[k];
      this.output[produced] = sum;
      produced += 1;
      this.phase += down;
      position += Math.floor(this.phase / up);
      this.phase %= up;
    }

    const consumed = position - (half - 1);
    buffer.copyWithin(0, consumed, this.length);
    this.length -= consumed;
    return this.output.subarray(0, produced);
  }

  #append(input) {
    const needed = this.length + input.length;
    if (needed > this.buffer.length) {
      const larger = new Float32Array(needed * 2);
      larger.set(this.buffer.subarray(0, this.length));
      this.buffer = larger;
    }
    this.buffer.set(input, this.length);
    this.length = needed;
  }
}

function sincKernel(half, cutoff, fraction) {
  const kernel = new Float32Array(2 * half);
  let total = 0;
  for (let k = 0; k < kernel.length; k += 1) {
    const x = k - (half - 1) - fraction;
    const angle = 2 * Math.PI * cutoff * x;
    const sinc = angle === 0 ? 1 : Math.sin(angle) / angle;
    const turn = (Math.PI * x) / half;
    const blackman = 0.42 + 0.5 * Math.cos(turn) + 0.08 * Math.cos(2 * turn);
    kernel[k] = sinc * blackman;
    total += kernel[k];
  }
  for (let k = 0; k < kernel.length; k += 1) kernel[k] /= total;
  return kernel;
}
