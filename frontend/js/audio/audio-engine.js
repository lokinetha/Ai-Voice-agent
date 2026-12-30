/** The browser side of audio: microphone capture and speaker output on one audio clock. */

const WORKLET_URL = new URL('./capture-worklet.js', import.meta.url);
const FADE_SECONDS = 0.015;

const MICROPHONE = {
  echoCancellation: true,
  noiseSuppression: true,
  autoGainControl: true,
  channelCount: 1,
};

const MIC_PROBLEMS = {
  NotAllowedError: 'denied',
  SecurityError: 'denied',
  NotFoundError: 'missing',
  OverconstrainedError: 'missing',
  NotReadableError: 'busy',
  AbortError: 'busy',
};

const MIC_MESSAGES = {
  insecure:
    'The browser only allows the microphone on a secure address. ' +
    'Open this page over https, or on this computer as http://localhost.',
  unsupported:
    'This browser cannot record audio. Use a current version of Chrome, Edge, Safari or Firefox.',
  denied:
    'Microphone access is blocked. Allow the microphone for this site in your browser settings, then start again.',
  missing: 'No microphone was found. Connect one, then start again.',
  busy: 'The microphone is in use by another app. Close that app, then start again.',
  failed: 'The microphone could not be started. Check that it works in another app, then start again.',
};

export class MicrophoneError extends Error {
  constructor(code) {
    super(MIC_MESSAGES[code]);
    this.name = 'MicrophoneError';
    this.code = code;
  }
}

export class AudioEngine {
  /** Create this inside a click handler: browsers keep audio silent until the person acts. */
  constructor() {
    // Lets iPhones play through the speaker while the microphone is open.
    if (navigator.audioSession) navigator.audioSession.type = 'play-and-record';
    this.context = new AudioContext({ latencyHint: 'interactive' });
    this.analyser = this.context.createAnalyser();
    this.analyser.fftSize = 512;
    this.analyser.connect(this.context.destination);
    this.waveform = new Float32Array(this.analyser.fftSize);
    this.microphone = null;
    this.wake = () => this.context.resume().catch(() => {});
    document.addEventListener('visibilitychange', this.wake);
    this.wake();
  }

  // ── Speaker ──────────────────────────────────────────────

  now() {
    return this.context.currentTime;
  }

  /** Start `audio` at `when`; returns a function that fades it out and stops it. */
  play({ samples, sampleRate }, when, onEnded) {
    const buffer = this.context.createBuffer(1, samples.length, sampleRate);
    buffer.copyToChannel(samples, 0);
    const source = this.context.createBufferSource();
    const gain = this.context.createGain();
    source.buffer = buffer;
    source.connect(gain).connect(this.analyser);
    source.onended = () => {
      gain.disconnect();
      onEnded();
    };
    source.start(when);
    return () => {
      const now = this.context.currentTime;
      gain.gain.setValueAtTime(1, now);
      gain.gain.linearRampToValueAtTime(0, now + FADE_SECONDS);
      source.stop(now + FADE_SECONDS);
    };
  }

  /** Current output loudness as RMS between 0 and 1. */
  outputLevel() {
    this.analyser.getFloatTimeDomainData(this.waveform);
    const energy = this.waveform.reduce((sum, value) => sum + value * value, 0);
    return Math.sqrt(energy / this.waveform.length);
  }

  // ── Microphone ───────────────────────────────────────────

  /**
   * Ask for the microphone and deliver 20 ms PCM frames.
   * @param {(frame: Int16Array) => void} onFrame
   * @param {() => void} onLost called when the device is unplugged or taken away
   * @throws {MicrophoneError}
   */
  async startMicrophone(onFrame, onLost) {
    if (!window.isSecureContext) throw new MicrophoneError('insecure');
    if (!navigator.mediaDevices?.getUserMedia || !this.context.audioWorklet) {
      throw new MicrophoneError('unsupported');
    }
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: MICROPHONE });
    } catch (error) {
      throw new MicrophoneError(MIC_PROBLEMS[error.name] ?? 'failed');
    }
    try {
      await this.context.audioWorklet.addModule(WORKLET_URL);
      if (this.context.state === 'closed') throw new MicrophoneError('failed');
      const source = this.context.createMediaStreamSource(stream);
      const node = new AudioWorkletNode(this.context, 'capture', {
        channelCount: 1,
        channelCountMode: 'explicit',
      });
      node.port.onmessage = ({ data }) => onFrame(data);
      // The worklet outputs silence; being connected is what keeps every browser running it.
      source.connect(node).connect(this.context.destination);
      stream.getAudioTracks()[0].onended = onLost;
      this.stopMicrophone();
      this.microphone = { stream, source, node };
    } catch (error) {
      for (const track of stream.getTracks()) track.stop();
      throw error instanceof MicrophoneError ? error : new MicrophoneError('failed');
    }
  }

  setMuted(muted) {
    for (const track of this.microphone?.stream.getAudioTracks() ?? []) track.enabled = !muted;
  }

  stopMicrophone() {
    if (!this.microphone) return;
    const { stream, source, node } = this.microphone;
    this.microphone = null;
    for (const track of stream.getTracks()) {
      track.onended = null;
      track.stop();
    }
    node.port.onmessage = null;
    node.port.postMessage('stop');
    source.disconnect();
    node.disconnect();
  }

  close() {
    document.removeEventListener('visibilitychange', this.wake);
    this.stopMicrophone();
    if (navigator.audioSession) navigator.audioSession.type = 'auto';
    if (this.context.state !== 'closed') this.context.close();
  }
}
