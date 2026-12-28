/**
 * The line between the caller and the agent, drawn as a row of bars.
 *
 * Direction carries the meaning: the caller's voice enters at the left and travels right,
 * the agent's voice enters at the right and travels left.
 */

const PITCH = 7;
const BAR = 3;
const STEP_MS = 40;
const REST = 0;
const BREAK = { from: 2, to: 6 };

const MOVING = new Set(['connecting', 'listening', 'hearing', 'thinking', 'speaking']);

export class VoiceLine {
  /** @param {() => number} readLevel loudness of whoever is talking, RMS between 0 and 1 */
  constructor(readLevel) {
    this.canvas = document.createElement('canvas');
    this.canvas.className = 'line__canvas';
    this.canvas.setAttribute('aria-hidden', 'true');
    this.readLevel = readLevel;
    this.phase = 'idle';
    this.bars = [];
    this.steps = 0;
    this.lastStep = 0;
    this.still = matchMedia('(prefers-reduced-motion: reduce)');
    this.darkMode = matchMedia('(prefers-color-scheme: dark)');
    this.redraw = () => this.#draw();
    this.darkMode.addEventListener('change', this.redraw);
    this.resizing = new ResizeObserver(() => this.#fit());
    this.resizing.observe(this.canvas);
  }

  setPhase(phase) {
    this.phase = phase;
    this.steps = 0;
    cancelAnimationFrame(this.frame);
    if (MOVING.has(phase) && !this.still.matches) {
      this.frame = requestAnimationFrame((time) => this.#animate(time));
    } else {
      this.bars.fill(REST);
      this.#draw();
    }
  }

  destroy() {
    cancelAnimationFrame(this.frame);
    this.darkMode.removeEventListener('change', this.redraw);
    this.resizing.disconnect();
  }

  #fit() {
    const { clientWidth, clientHeight } = this.canvas;
    this.canvas.width = clientWidth * devicePixelRatio;
    this.canvas.height = clientHeight * devicePixelRatio;
    const count = Math.max(1, Math.floor(clientWidth / PITCH));
    this.bars = Array.from({ length: count }, (_, i) => this.bars[i] ?? REST);
    this.#draw();
  }

  #animate(time) {
    if (time - this.lastStep >= STEP_MS) {
      this.lastStep = time;
      this.steps += 1;
      this.#advance();
      this.#draw();
    }
    this.frame = requestAnimationFrame((next) => this.#animate(next));
  }

  #advance() {
    const { bars, phase, steps } = this;
    if (phase === 'connecting' || phase === 'thinking') {
      // Connecting reaches across the whole line; thinking stays at the agent's end.
      const from = phase === 'thinking' ? Math.floor(bars.length * 0.7) : 0;
      const span = bars.length - 1 - from;
      const swing = Math.abs(((steps / 14) % 2) - 1);
      const peak = from + (1 - swing) * span;
      this.bars = bars.map((_, i) => (i < from ? REST : Math.max(REST, 0.45 - Math.abs(i - peak) * 0.12)));
      return;
    }
    const level = Math.max(0, Math.min(1, (20 * Math.log10(this.readLevel() + 1e-6) + 48) / 38));
    if (phase === 'speaking') this.bars = [...bars.slice(1), level];
    else this.bars = [level, ...bars.slice(0, -1)];
  }

  #draw() {
    const { canvas, bars, phase } = this;
    const context = canvas.getContext('2d');
    const { clientWidth: width, clientHeight: height } = canvas;
    context.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0);
    context.clearRect(0, 0, width, height);
    context.fillStyle = getComputedStyle(canvas).color;
    const broken = phase === 'muted' || phase === 'typing' || phase === 'lost';
    const inset = (width - (bars.length * PITCH - (PITCH - BAR))) / 2;
    bars.forEach((level, i) => {
      if (broken && i >= BREAK.from && i <= BREAK.to) return;
      const size = Math.max(BAR, (this.still.matches ? this.#stillLevel(i) : level) * height);
      context.globalAlpha = size > BAR ? 1 : 0.55;
      context.beginPath();
      context.roundRect(inset + i * PITCH, (height - size) / 2, BAR, size, BAR / 2);
      context.fill();
    });
  }

  /** Without motion, the half of whoever is talking is simply raised. */
  #stillLevel(index) {
    const onLeft = index < this.bars.length / 2;
    if (this.phase === 'hearing') return onLeft ? 0.6 : REST;
    if (this.phase === 'speaking') return onLeft ? REST : 0.6;
    return REST;
  }
}
