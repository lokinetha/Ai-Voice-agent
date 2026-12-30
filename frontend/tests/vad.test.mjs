import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';

import { FRAME_SAMPLES, FrameCutter, SPEECH_RATE, parseWav } from '../js/audio/pcm.js';
import { Resampler } from '../js/audio/resampler.js';
import { VoiceActivityDetector } from '../js/audio/vad.js';
import { frames, randomSource } from './helpers.mjs';

function listen({ guarded = false } = {}) {
  const heard = { utterances: [], current: null };
  const vad = new VoiceActivityDetector({
    onStart: (start) => {
      heard.current = [...start];
    },
    onFrame: (frame) => heard.current.push(frame),
    onEnd: () => {
      heard.utterances.push(heard.current);
      heard.current = null;
    },
  });
  vad.guarded = guarded;
  const random = randomSource(3);
  const feed = (ms, options) => frames(ms, { ...options, random }).forEach((frame) => vad.push(frame));
  return { vad, heard, feed };
}

describe('VoiceActivityDetector', () => {
  test('stays quiet in a quiet room', () => {
    const { heard, feed } = listen();
    feed(5000);
    assert.equal(heard.current, null);
    assert.equal(heard.utterances.length, 0);
  });

  test('delivers one utterance with 250 ms before and 700 ms after the speech', () => {
    const { vad, heard, feed } = listen();
    feed(1000);
    const speech = frames(1000, { voice: 0.2 });
    speech.forEach((frame) => vad.push(frame));
    feed(1000);
    assert.equal(heard.utterances.length, 1);
    const [utterance] = heard.utterances;
    const firstSpoken = utterance.indexOf(speech[0]);
    assert.ok(firstSpoken >= 12 && firstSpoken <= 13, `pre-roll was ${firstSpoken * 20} ms`);
    const after = utterance.length - 1 - utterance.indexOf(speech.at(-1));
    assert.ok(after * 20 >= 680 && after * 20 <= 720, `hangover was ${after * 20} ms`);
    assert.ok(speech.every((frame) => utterance.includes(frame)), 'no spoken frame is lost');
  });

  test('a pause inside a sentence does not split it', () => {
    const { heard, feed } = listen();
    feed(1000);
    feed(600, { voice: 0.2 });
    feed(500);
    feed(600, { voice: 0.2 });
    feed(900);
    assert.equal(heard.utterances.length, 1);
  });

  test('ignores clicks, also as a reason to keep listening', () => {
    const { heard, feed } = listen();
    feed(1000);
    feed(60, { voice: 0.5 });
    feed(500);
    assert.equal(heard.current, null);
    feed(600, { voice: 0.2 });
    feed(400);
    feed(20, { voice: 0.5 });
    feed(320);
    assert.equal(heard.utterances.length, 1);
  });

  test('absorbs a fan that starts running', () => {
    const { heard, feed } = listen();
    feed(2000, { noise: 0.0005 });
    feed(8000, { noise: 0.02 });
    const before = heard.utterances.length;
    assert.equal(heard.current, null, 'no longer mistakes the fan for speech');
    feed(5000, { noise: 0.02 });
    assert.equal(heard.utterances.length, before);
    feed(800, { noise: 0.02, voice: 0.3 });
    assert.notEqual(heard.current, null, 'still hears speech over the fan');
  });

  test('is not fooled by the zeros a starting microphone delivers', () => {
    const { heard, feed } = listen();
    feed(1000, { noise: 0 });
    feed(3000, { noise: 0.001 });
    assert.equal(heard.current, null);
    assert.equal(heard.utterances.length, 0);
  });

  test('needs longer and louder speech while the agent is talking', () => {
    const { heard, feed } = listen({ guarded: true });
    feed(1000);
    feed(200, { voice: 0.2 });
    feed(400);
    feed(1000, { voice: 0.006 });
    assert.equal(heard.current, null, 'short or faint sound is taken for echo');
    feed(600);
    feed(320, { voice: 0.2 });
    assert.notEqual(heard.current, null, 'sustained speech interrupts');
  });

  test('cuts an endless utterance and carries on without repeating audio', () => {
    const { heard, feed, vad } = listen();
    feed(500);
    const random = randomSource(9);
    // Alternating loudness, like syllables, so the noise floor cannot swallow it.
    for (let i = 0; i < 80; i += 1) {
      feed(300, { voice: 0.2 });
      frames(200, { random }).forEach((frame) => vad.push(frame));
    }
    feed(1000);
    assert.equal(heard.utterances.length, 2);
    assert.equal(heard.utterances[0].length, 1500);
    const first = new Set(heard.utterances[0]);
    assert.ok(heard.utterances[1].every((frame) => !first.has(frame)));
  });

  test('cancel forgets the utterance in progress', () => {
    const { vad, heard, feed } = listen();
    feed(500);
    feed(400, { voice: 0.2 });
    assert.equal(vad.cancel(), true);
    assert.equal(vad.cancel(), false);
    feed(1500);
    assert.equal(heard.utterances.length, 0);
  });

  for (const name of ['sample_input.wav', 'telugu_input.wav']) {
    test(`finds the speech in ${name}`, () => {
      const file = readFileSync(new URL(`../../${name}`, import.meta.url));
      const recording = parseWav(file.buffer.slice(file.byteOffset, file.byteOffset + file.length));
      const { vad, heard, feed } = listen();
      feed(1000);
      const cutter = new FrameCutter(FRAME_SAMPLES, (frame) => vad.push(frame));
      cutter.push(new Resampler(recording.sampleRate, SPEECH_RATE).process(recording.samples));
      feed(1200);
      assert.ok(heard.utterances.length >= 1);
      const seconds = heard.utterances.reduce((sum, utterance) => sum + utterance.length * 0.02, 0);
      const length = recording.samples.length / recording.sampleRate;
      assert.ok(seconds > length * 0.4, `kept ${seconds.toFixed(1)} s of ${length.toFixed(1)} s`);
    });
  }
});
