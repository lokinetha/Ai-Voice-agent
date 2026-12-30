import { FRAME_MS, parseWav } from '../audio/pcm.js';
import { PlaybackQueue } from '../audio/playback-queue.js';
import { VoiceActivityDetector } from '../audio/vad.js';
import { LiveClient, LiveError } from './live-client.js';
import { phaseOf } from './phase.js';

// Sound leaves the speaker, and echoes, a little after playback has finished.
const ECHO_TAIL_FRAMES = 400 / FRAME_MS;

/**
 * One live conversation: microphone, server connection and speaker working together.
 *
 * Every connection gets a fresh LiveSession; the page passes `conversationId` to carry on an
 * earlier conversation after the connection dropped.
 */
export class LiveSession {
  /**
   * @param {object} options
   * @param {string} options.url WebSocket address
   * @param {(options?: {renew: boolean}) => Promise<string>} options.getToken access token source
   * @param {() => object} options.createAudio returns an AudioEngine
   * @param {object} options.handlers
   * @param {(phase: string) => void} options.handlers.onPhase
   * @param {(message: object) => void} options.handlers.onMessage conversation messages to display
   * @param {(error: Error) => void} options.handlers.onProblem something to tell the person
   * @param {typeof WebSocket} [options.Socket]
   */
  constructor({ url, getToken, createAudio, handlers, Socket }) {
    this.getToken = getToken;
    this.createAudio = createAudio;
    this.handlers = handlers;
    this.client = new LiveClient(
      url,
      {
        onMessage: (message) => this.#onMessage(message),
        onAudio: (header, wav) => this.#onAudio(header, wav),
        onLost: (error) => this.#onLost(error),
      },
      Socket,
    );
    this.vad = new VoiceActivityDetector({
      onStart: (frames) => this.#onSpeechStart(frames),
      onFrame: (frame) => this.client.sendAudio(frame),
      onEnd: () => this.#onSpeechEnd(),
    });
    this.state = {
      connection: 'idle',
      microphone: 'off',
      userSpeaking: false,
      awaitingReply: false,
      replying: false,
      playing: false,
    };
    this.phase = 'idle';
    this.conversationId = null;
    this.latestTurn = 0;
    this.interruptedThrough = 0;
    this.interruptSent = false;
    /** While an answer is awaited: the server already knows what was asked. */
    this.understood = false;
    this.openingMicrophone = null;
    this.echoFrames = 0;
    this.microphoneLevel = 0;
    this.ended = false;
  }

  /**
   * Start talking. Call from a click handler.
   * Rejects with a MicrophoneError or LiveError; the session is then finished.
   */
  async start({ agentId, language, conversationId, withMicrophone, voiceInterrupts }) {
    this.voiceInterrupts = voiceInterrupts;
    this.audio = this.createAudio();
    this.playback = new PlaybackQueue(this.audio, {
      onStart: () => this.#set({ playing: true }),
      onIdle: () => this.#set({ playing: false }),
    });
    this.#set({ connection: 'connecting' });
    try {
      if (withMicrophone) await this.openMicrophone();
      const ready = await this.#connect({ agentId, language, conversationId });
      if (this.ended) return null;
      this.conversationId = ready.conversation_id;
      this.#set({ connection: 'open' });
      return ready;
    } catch (error) {
      if (this.ended) return null;
      this.#shutDown('idle');
      throw error;
    }
  }

  /** Turn the microphone on, also when the conversation began by typing. */
  openMicrophone() {
    // Asked again while the browser is still opening it: a second recording could not be stopped.
    this.openingMicrophone ??= this.#startMicrophone().finally(() => {
      this.openingMicrophone = null;
    });
    return this.openingMicrophone;
  }

  async #startMicrophone() {
    await this.audio.startMicrophone(
      (frame) => this.#onFrame(frame),
      () => {
        this.#releaseMicrophone();
        this.handlers.onProblem(
          new LiveError(
            'MICROPHONE_LOST',
            'The microphone was disconnected. You can keep typing, or turn it on again.',
          ),
        );
      },
    );
    if (this.ended) this.audio.stopMicrophone();
    else this.#set({ microphone: 'on' });
  }

  setMuted(muted) {
    this.audio.setMuted(muted);
    this.microphoneLevel = 0;
    // Muting mid-sentence means "that is all I wanted to say".
    if (muted) this.#finishUtterance();
    this.#set({ microphone: muted ? 'muted' : 'on' });
  }

  sendText(text) {
    // More frames of a sound being heard would reach the server as an interruption of the answer.
    if (this.vad.cancel()) this.state.userSpeaking = false;
    this.#stopReply();
    this.client.sendText(text);
    this.understood = true;
    this.#set({ awaitingReply: true });
  }

  /** Cut the agent off and forget what it was answering. */
  interrupt() {
    this.#stopReply(true);
    this.#set({});
  }

  /** Loudness of the agent as heard now, RMS between 0 and 1. */
  get outputLevel() {
    return this.ended ? 0 : this.audio.outputLevel();
  }

  /** Hang up. */
  end() {
    if (this.ended) return;
    this.client.close();
    this.#shutDown('idle');
  }

  // ── Speech from the person ───────────────────────────────

  #onFrame(frame) {
    const { connection, microphone, awaitingReply, replying, playing } = this.state;
    this.echoFrames = playing ? ECHO_TAIL_FRAMES : Math.max(0, this.echoFrames - 1);
    // A cough must not cancel an answer that is on its way. Before the question is understood,
    // more speech still belongs to it.
    const answerComing = replying || (awaitingReply && this.understood);
    this.vad.guarded = this.echoFrames > 0 || answerComing;
    const listening =
      connection === 'open' && microphone === 'on' && (this.voiceInterrupts || !this.vad.guarded);
    const db = listening || this.vad.speaking ? this.vad.push(frame) : this.vad.observe(frame);
    this.microphoneLevel = microphone === 'on' ? 10 ** (db / 20) : 0;
  }

  #onSpeechStart(frames) {
    this.#stopReply();
    for (const frame of frames) this.client.sendAudio(frame);
    this.#set({ userSpeaking: true });
  }

  #onSpeechEnd() {
    this.client.endUtterance();
    this.understood = false;
    this.#set({ userSpeaking: false, awaitingReply: true });
  }

  #finishUtterance() {
    if (this.vad.cancel()) this.#onSpeechEnd();
  }

  /** Barge-in: silence the current answer here at once and tell the server to stop making it. */
  #stopReply(discard = false) {
    const { awaitingReply, replying, playing } = this.state;
    if (!awaitingReply && !replying && !playing) return;
    this.client.interrupt(discard);
    this.interruptSent = true;
    this.interruptedThrough = this.latestTurn;
    this.playback.dropThrough(this.latestTurn);
    this.handlers.onMessage({ type: 'interrupted', turn: this.latestTurn, audible: playing });
    Object.assign(this.state, { awaitingReply: false, replying: false });
  }

  // ── Messages from the server ─────────────────────────────

  #onMessage(message) {
    const { type, turn } = message;
    if (turn) this.latestTurn = Math.max(this.latestTurn, turn);
    const stale = turn <= this.interruptedThrough;

    if (type === 'error') {
      // A failed answer gets no "turn_end": close it here, as far as it came.
      this.handlers.onMessage({ type: 'interrupted', turn: this.latestTurn });
      this.#set({ awaitingReply: false, replying: false });
      this.handlers.onProblem(new LiveError(message.code, message.message));
      return;
    }
    this.handlers.onMessage(message);
    if (type === 'interrupted') {
      this.interruptedThrough = Math.max(this.interruptedThrough, turn);
      this.playback.dropThrough(turn);
      // Confirms our own interruption: the person may already be waiting for the next answer.
      if (this.interruptSent) {
        this.interruptSent = false;
        return;
      }
    }
    if (stale) return;
    if (type === 'transcript') this.understood = true;
    if (type === 'no_speech' || type === 'turn_end' || type === 'interrupted') {
      this.#set({ awaitingReply: false, replying: false });
    }
  }

  #onAudio({ turn }, wav) {
    this.latestTurn = Math.max(this.latestTurn, turn);
    let audio;
    try {
      audio = parseWav(wav);
    } catch (error) {
      console.error('Skipping a sentence that could not be decoded', error);
      return;
    }
    if (this.playback.enqueue(turn, audio)) this.#set({ awaitingReply: false, replying: true });
  }

  // ── Connection ───────────────────────────────────────────

  async #connect(options) {
    const token = await this.getToken();
    if (this.ended) return null;
    try {
      return await this.client.connect({ ...options, token });
    } catch (error) {
      if (error.code !== 'UNAUTHORIZED' || this.ended) throw error;
      const renewed = await this.getToken({ renew: true });
      if (this.ended) return null;
      return this.client.connect({ ...options, token: renewed });
    }
  }

  #onLost(error) {
    // Continued in another connection: there is nothing left here to reconnect to.
    this.#shutDown(error.code === 'REPLACED' ? 'idle' : 'lost');
    this.handlers.onProblem(error);
  }

  #releaseMicrophone() {
    this.audio.stopMicrophone();
    this.microphoneLevel = 0;
    this.#finishUtterance();
    this.#set({ microphone: 'off' });
  }

  #shutDown(connection) {
    this.ended = true;
    // The rest of an unfinished answer is not coming any more.
    this.handlers.onMessage({
      type: 'interrupted',
      turn: this.latestTurn,
      audible: this.state.playing,
    });
    this.vad.cancel();
    this.playback.dropThrough(Infinity);
    this.audio.close();
    this.microphoneLevel = 0;
    this.#set({
      connection,
      microphone: 'off',
      userSpeaking: false,
      awaitingReply: false,
      replying: false,
      playing: false,
    });
  }

  #set(changes) {
    Object.assign(this.state, changes);
    const phase = phaseOf(this.state);
    if (phase === this.phase) return;
    this.phase = phase;
    this.handlers.onPhase(phase);
  }
}
