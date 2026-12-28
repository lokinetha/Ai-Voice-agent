import assert from 'node:assert/strict';
import { beforeEach, describe, test } from 'node:test';

import { PlaybackQueue } from '../js/audio/playback-queue.js';

class FakeOutput {
  time = 0;
  played = [];

  now() {
    return this.time;
  }

  play(audio, when, onEnded) {
    const sound = { audio, when, onEnded, stopped: false };
    this.played.push(sound);
    return () => {
      sound.stopped = true;
    };
  }
}

const seconds = (duration, sampleRate = 22050) => ({
  samples: new Float32Array(duration * sampleRate),
  sampleRate,
});

describe('PlaybackQueue', () => {
  let output;
  let events;
  let queue;

  beforeEach(() => {
    output = new FakeOutput();
    events = [];
    queue = new PlaybackQueue(output, {
      onStart: (turn) => events.push(`start ${turn}`),
      onIdle: () => events.push('idle'),
    });
  });

  test('plays sentences in order without gaps, even at different sample rates', () => {
    queue.enqueue(1, seconds(1));
    output.time = 0.5;
    queue.enqueue(1, seconds(2, 16000));
    queue.enqueue(1, seconds(1));
    const starts = output.played.map((sound) => sound.when);
    assert.ok(Math.abs(starts[1] - starts[0] - 1) < 1e-9);
    assert.ok(Math.abs(starts[2] - starts[1] - 2) < 1e-9);
  });

  test('a sentence that arrives late starts now, not in the past', () => {
    queue.enqueue(1, seconds(1));
    output.time = 5;
    queue.enqueue(1, seconds(1));
    assert.ok(output.played[1].when >= 5);
  });

  test('reports the start of an answer and its real end', () => {
    queue.enqueue(1, seconds(1));
    queue.enqueue(1, seconds(1));
    output.played[0].onEnded();
    assert.deepEqual(events, ['start 1']);
    output.played[1].onEnded();
    assert.deepEqual(events, ['start 1', 'idle']);
    assert.equal(queue.playing, false);
  });

  test('an interrupted turn stops at once and its late sentences are ignored', () => {
    queue.enqueue(1, seconds(1));
    queue.enqueue(1, seconds(1));
    queue.dropThrough(1);
    assert.ok(output.played.every((sound) => sound.stopped));
    assert.deepEqual(events, ['start 1', 'idle']);
    assert.equal(queue.enqueue(1, seconds(1)), false);
    output.played.forEach((sound) => sound.onEnded());
    assert.deepEqual(events, ['start 1', 'idle'], 'end events of stopped sounds change nothing');

    output.time = 0.2;
    assert.equal(queue.enqueue(2, seconds(1)), true);
    assert.ok(output.played.at(-1).when < 0.3, 'the next answer does not wait for the dropped one');
  });

  test('dropping an old turn leaves the current one alone', () => {
    queue.enqueue(2, seconds(1));
    queue.dropThrough(1);
    assert.equal(output.played[0].stopped, false);
    assert.equal(queue.playing, true);
  });

  test('ignores empty audio', () => {
    assert.equal(queue.enqueue(1, seconds(0)), false);
    assert.equal(queue.playing, false);
  });
});
