import { FRAME_SAMPLES, FrameCutter, SPEECH_RATE } from './pcm.js';
import { Resampler } from './resampler.js';

/** Runs on the audio thread: microphone audio in, 20 ms frames of 16 kHz PCM out. */
class CaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.stopped = false;
    this.resampler = new Resampler(sampleRate, SPEECH_RATE);
    this.cutter = new FrameCutter(FRAME_SAMPLES, (frame) =>
      this.port.postMessage(frame, [frame.buffer]),
    );
    this.port.onmessage = () => {
      this.stopped = true;
    };
  }

  process([microphone]) {
    if (this.stopped) return false;
    if (microphone.length > 0) this.cutter.push(this.resampler.process(microphone[0]));
    return true;
  }
}

registerProcessor('capture', CaptureProcessor);
