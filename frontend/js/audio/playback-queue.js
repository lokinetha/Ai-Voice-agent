/**
 * Plays the agent's sentences back to back and forgets those of interrupted turns.
 *
 * Knows nothing about Web Audio: `output.play(audio, when, onEnded)` starts a sound at a time on
 * the `output.now()` clock and returns a function that stops it.
 */

// Enough head start for the browser to schedule a sound without clipping its beginning.
const LEAD_SECONDS = 0.04;

export class PlaybackQueue {
  constructor(output, { onStart = () => {}, onIdle = () => {} } = {}) {
    this.output = output;
    this.onStart = onStart;
    this.onIdle = onIdle;
    this.sounds = new Set();
    this.endsAt = 0;
    this.droppedThrough = 0;
  }

  get playing() {
    return this.sounds.size > 0;
  }

  /**
   * Schedule a sentence straight after the previous one.
   * @param {number} turn conversation turn the sentence belongs to
   * @param {{samples: Float32Array, sampleRate: number}} audio
   * @returns {boolean} false when the turn was already interrupted
   */
  enqueue(turn, audio) {
    if (turn <= this.droppedThrough || audio.samples.length === 0) return false;
    const wasPlaying = this.playing;
    const startsAt = Math.max(this.output.now() + LEAD_SECONDS, this.endsAt);
    this.endsAt = startsAt + audio.samples.length / audio.sampleRate;

    const sound = { turn, stop: null };
    this.sounds.add(sound);
    sound.stop = this.output.play(audio, startsAt, () => this.#finished(sound));
    if (!wasPlaying) this.onStart(turn);
    return true;
  }

  /** Silence every sentence up to and including `turn`, now and in future. */
  dropThrough(turn) {
    this.droppedThrough = Math.max(this.droppedThrough, turn);
    const stale = [...this.sounds].filter((sound) => sound.turn <= this.droppedThrough);
    if (stale.length === 0) return;
    for (const sound of stale) {
      this.sounds.delete(sound);
      sound.stop();
    }
    if (!this.playing) {
      this.endsAt = 0;
      this.onIdle();
    }
  }

  #finished(sound) {
    if (this.sounds.delete(sound) && !this.playing) this.onIdle();
  }
}
