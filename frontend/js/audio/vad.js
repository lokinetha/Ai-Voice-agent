import { FRAME_MS, SPEECH_RATE } from './pcm.js';

/**
 * Decides when someone is speaking, from 20 ms frames of 16 kHz audio.
 *
 * Loudness is compared with a noise floor that follows the quietest moments of the last few
 * seconds, so a fan or street noise is absorbed. Audio from just before speech was noticed is
 * kept and delivered with it: the first syllable is not cut off.
 */

const frames = (ms) => Math.round(ms / FRAME_MS);

const PRE_ROLL = frames(250);
const HANGOVER = frames(700);
const ONSET = frames(120);
// While the agent is talking, demand longer and louder speech: leftover echo is short and quiet.
const GUARDED_ONSET = frames(300);
const GUARD_DB = 8;
const START_DB = 10;
const CONTINUE_DB = 6;
const QUIETEST_START_DB = -50;
const QUIETEST_CONTINUE_DB = -56;
const LONGEST_UTTERANCE = frames(30000);

const FLOOR_BUCKET = frames(200);
const FLOOR_BUCKETS = 15;
const DEFAULT_FLOOR_DB = -60;
const DIGITAL_SILENCE_DB = -90;

export class VoiceActivityDetector {
  /**
   * @param {object} events
   * @param {(frames: Int16Array[]) => void} events.onStart speech began; includes the pre-roll
   * @param {(frame: Int16Array) => void} events.onFrame speech continues
   * @param {() => void} events.onEnd the speaker stopped
   */
  constructor({ onStart, onFrame, onEnd }) {
    this.events = { onStart, onFrame, onEnd };
    this.level = new LevelMeter();
    this.floor = new NoiseFloor();
    /** True while the agent's own voice may leak into the microphone. */
    this.guarded = false;
    this.speaking = false;
    this.#rest();
  }

  /** Track background noise without reporting speech. */
  observe(frame) {
    const db = this.level.measure(frame);
    this.floor.update(db);
    this.#remember(frame);
    return db;
  }

  /** Process one frame and fire events. Returns its loudness in dBFS. */
  push(frame) {
    const floor = this.floor.value;
    const db = this.observe(frame);
    if (this.speaking) this.#whileSpeaking(frame, db, floor);
    else this.#whileQuiet(db, floor);
    return db;
  }

  /** Forget the current utterance. Returns true when one was in progress. */
  cancel() {
    const wasSpeaking = this.speaking;
    this.speaking = false;
    this.#rest();
    return wasSpeaking;
  }

  #rest() {
    this.recent = [];
    this.evidence = 0;
    this.sinceOnset = 0;
    this.quiet = 0;
    this.loudRun = 0;
    this.spoken = 0;
  }

  #remember(frame) {
    this.recent.push(frame);
    if (this.recent.length > PRE_ROLL + 2 * GUARDED_ONSET) this.recent.shift();
  }

  #whileQuiet(db, floor) {
    const threshold = Math.max(floor + START_DB, QUIETEST_START_DB) + (this.guarded ? GUARD_DB : 0);
    this.evidence = db > threshold ? this.evidence + 1 : Math.max(0, this.evidence - 1);
    this.sinceOnset = this.evidence === 0 ? 0 : this.sinceOnset + 1;
    if (this.evidence < (this.guarded ? GUARDED_ONSET : ONSET)) return;

    const utterance = this.recent.slice(-(this.sinceOnset + PRE_ROLL));
    this.#rest();
    this.speaking = true;
    this.spoken = utterance.length;
    this.events.onStart(utterance);
  }

  #whileSpeaking(frame, db, floor) {
    this.events.onFrame(frame);
    this.spoken += 1;
    this.loudRun = db > Math.max(floor + CONTINUE_DB, QUIETEST_CONTINUE_DB) ? this.loudRun + 1 : 0;
    // A loud frame or two is a click, not a word: it must not extend the utterance.
    this.quiet = this.loudRun >= 3 ? 0 : this.quiet + 1;
    if (this.quiet < HANGOVER && this.spoken < LONGEST_UTTERANCE) return;
    this.cancel();
    this.events.onEnd();
  }
}

/** Loudness of a frame in dBFS after removing rumble and mains hum below about 100 Hz. */
class LevelMeter {
  constructor() {
    this.keep = 1 / (1 + (2 * Math.PI * 100) / SPEECH_RATE);
    this.lastInput = 0;
    this.lastOutput = 0;
  }

  measure(frame) {
    let energy = 0;
    for (const value of frame) {
      const sample = value / 32768;
      this.lastOutput = this.keep * (this.lastOutput + sample - this.lastInput);
      this.lastInput = sample;
      energy += this.lastOutput * this.lastOutput;
    }
    return 10 * Math.log10(energy / frame.length + 1e-12);
  }
}

/** Minimum of the smoothed loudness over the last three seconds. */
class NoiseFloor {
  constructor() {
    this.minima = [Infinity];
    this.inBucket = 0;
    this.smoothed = null;
  }

  get value() {
    const lowest = Math.min(...this.minima);
    return Number.isFinite(lowest) ? Math.max(-75, Math.min(-25, lowest)) : DEFAULT_FLOOR_DB;
  }

  update(db) {
    // Browsers deliver pure zeros while a microphone starts; that says nothing about the room.
    if (db < DIGITAL_SILENCE_DB) return;
    this.smoothed = this.smoothed === null ? db : 0.7 * this.smoothed + 0.3 * db;
    if (this.inBucket === FLOOR_BUCKET) {
      this.minima.push(Infinity);
      if (this.minima.length > FLOOR_BUCKETS) this.minima.shift();
      this.inBucket = 0;
    }
    const last = this.minima.length - 1;
    this.minima[last] = Math.min(this.minima[last], this.smoothed);
    this.inBucket += 1;
  }
}
