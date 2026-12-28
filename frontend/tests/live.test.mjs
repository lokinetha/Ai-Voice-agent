import assert from 'node:assert/strict';
import { beforeEach, describe, mock, test } from 'node:test';

import { LiveSession } from '../js/live/live-session.js';
import { phaseOf } from '../js/live/phase.js';
import { Transcript } from '../js/live/transcript.js';
import { frames, randomSource, sine, wav } from './helpers.mjs';

class FakeSocket {
  static OPEN = 1;
  static all = [];

  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.sent = [];
    FakeSocket.all.push(this);
  }

  send(data) {
    this.sent.push(typeof data === 'string' ? JSON.parse(data) : data);
  }

  close() {
    this.readyState = 3;
  }

  open() {
    this.readyState = FakeSocket.OPEN;
    this.onopen();
  }

  json(message) {
    this.onmessage({ data: JSON.stringify(message) });
  }

  speak(turn, seconds = 1) {
    this.json({ type: 'audio', turn, seq: 0, text: 'Hello.' });
    this.onmessage({ data: wav(sine(300, 22050, seconds), 22050) });
  }

  /** Control messages in order, with a run of audio frames shown as one "audio". */
  get log() {
    const kinds = this.sent.map((item) => (ArrayBuffer.isView(item) ? 'audio' : item.type));
    return kinds.filter((kind, i) => kind !== 'audio' || kinds[i - 1] !== 'audio');
  }
}

class FakeAudio {
  sounds = [];
  closed = false;

  now() {
    return 0;
  }

  play(audio, when, onEnded) {
    const sound = { stopped: false, onEnded };
    this.sounds.push(sound);
    return () => {
      sound.stopped = true;
    };
  }

  async startMicrophone(onFrame, onLost) {
    if (this.microphoneError) throw this.microphoneError;
    Object.assign(this, { onFrame, onLost });
  }

  setMuted() {}

  stopMicrophone() {}

  close() {
    this.closed = true;
  }
}

const settle = () => new Promise((resolve) => setImmediate(resolve));

function harness({ microphoneError } = {}) {
  const phases = [];
  const messages = [];
  const problems = [];
  const tokens = [];
  const audio = new FakeAudio();
  audio.microphoneError = microphoneError;
  const session = new LiveSession({
    url: 'ws://test/live',
    getToken: async (options) => {
      tokens.push(options?.renew ? 'renewed' : 'current');
      return tokens.at(-1);
    },
    createAudio: () => audio,
    handlers: {
      onPhase: (phase) => phases.push(phase),
      onMessage: (message) => messages.push(message),
      onProblem: (error) => problems.push(error.message),
    },
    Socket: FakeSocket,
  });
  const random = randomSource(5);
  const feed = (ms, voice = 0) => frames(ms, { voice, random }).forEach((frame) => audio.onFrame(frame));
  return { session, audio, phases, messages, problems, tokens, feed };
}

async function connected({ withMicrophone = true, voiceInterrupts = true } = {}) {
  const world = harness();
  const starting = world.session.start({
    agentId: 'a1',
    language: 'auto',
    conversationId: null,
    withMicrophone,
    voiceInterrupts,
  });
  await settle();
  const socket = FakeSocket.all.at(-1);
  if (withMicrophone) world.feed(1000);
  socket.open();
  socket.json({ type: 'ready', session_id: 's1', conversation_id: 'c1', agent: { id: 'a1', name: 'Asha' } });
  await starting;
  return { ...world, socket };
}

describe('LiveSession', () => {
  beforeEach(() => {
    FakeSocket.all = [];
  });

  test('sends the token in the first message, never in the address', async () => {
    const { socket, session, phases } = await connected();
    assert.equal(socket.url, 'ws://test/live');
    assert.deepEqual(socket.sent[0], {
      type: 'start',
      token: 'current',
      agent_id: 'a1',
      language: 'auto',
      conversation_id: null,
    });
    assert.equal(session.conversationId, 'c1');
    assert.deepEqual(phases, ['connecting', 'listening']);
  });

  test('runs a whole turn: speech, thinking, answer, listening again', async () => {
    const { socket, feed, phases, messages, audio } = await connected();
    feed(1000);
    assert.deepEqual(socket.log, ['start'], 'silence is not sent');
    feed(600, 0.2);
    feed(800);
    assert.deepEqual(socket.log, ['start', 'audio', 'end_of_utterance']);
    socket.json({ type: 'transcript', turn: 1, text: 'Hi', language: 'en-IN', stt_ms: 300 });
    socket.json({ type: 'agent_text', turn: 1, delta: 'Hello.' });
    socket.speak(1);
    socket.json({ type: 'turn_end', turn: 1, text: 'Hello.', metrics: {} });
    assert.equal(phases.at(-1), 'speaking', 'still audible after the server has finished');
    audio.sounds[0].onEnded();
    assert.deepEqual(phases, ['connecting', 'listening', 'hearing', 'thinking', 'speaking', 'listening']);
    assert.deepEqual(messages.map((m) => m.type), ['transcript', 'agent_text', 'turn_end']);
  });

  test('speaking over the agent silences it, tells the server first, then sends the new speech', async () => {
    const { socket, feed, audio, phases } = await connected({});
    feed(1000);
    startAnswer(socket, 1);
    feed(200, 0.2);
    assert.equal(audio.sounds[0].stopped, false, 'a short noise does not interrupt');
    feed(500);
    feed(600, 0.2);
    assert.equal(audio.sounds[0].stopped, true);
    assert.equal(phases.at(-1), 'hearing');
    assert.deepEqual(socket.log, ['start', 'interrupt', 'audio']);

    const before = audio.sounds.length;
    socket.speak(1);
    assert.equal(audio.sounds.length, before, 'late audio of the interrupted turn is dropped');
    feed(800);
    socket.json({ type: 'interrupted', turn: 1 });
    assert.equal(phases.at(-1), 'thinking', 'the confirmation does not end the new turn');
    socket.speak(2);
    assert.equal(audio.sounds.length, before + 1);
    assert.equal(phases.at(-1), 'speaking');
  });

  test('typing during an answer interrupts it; quick successive messages keep waiting', async () => {
    const { session, socket, phases, messages } = await connected({ withMicrophone: false });
    assert.equal(phases.at(-1), 'typing');
    session.sendText('one');
    session.sendText('two');
    assert.deepEqual(socket.log, ['start', 'text', 'interrupt', 'text']);
    socket.json({ type: 'interrupted', turn: 1 });
    assert.equal(phases.at(-1), 'thinking');
    assert.equal(messages.at(-1).type, 'interrupted');
  });

  test('typing while a sound is being heard: nothing after the text cancels its answer', async () => {
    const { session, socket, feed, phases } = await connected();
    feed(500);
    feed(200, 0.2);
    assert.equal(phases.at(-1), 'hearing');
    session.sendText('What is the price?');
    assert.equal(phases.at(-1), 'thinking');
    feed(200, 0.2);
    feed(800);
    assert.deepEqual(socket.log, ['start', 'audio', 'text']);
  });

  for (const voiceInterrupts of [true, false]) {
    test(`a cough before the answer is heard does not cancel it (voiceInterrupts: ${voiceInterrupts})`, async () => {
      const { socket, feed, phases } = await connected({ voiceInterrupts });
      feed(500);
      feed(600, 0.2);
      feed(800);
      socket.json({ type: 'transcript', turn: 1, text: 'Hi', language: 'en-IN', stt_ms: 300 });
      feed(160, 0.2);
      feed(800);
      assert.deepEqual(socket.log, ['start', 'audio', 'end_of_utterance']);
      assert.equal(phases.at(-1), 'thinking');
    });

    test(`speech goes on after a pause until it is understood (voiceInterrupts: ${voiceInterrupts})`, async () => {
      const { socket, feed } = await connected({ voiceInterrupts });
      feed(500);
      feed(600, 0.2);
      feed(800);
      feed(200, 0.2);
      assert.deepEqual(socket.log, ['start', 'audio', 'end_of_utterance', 'interrupt', 'audio']);
    });
  }

  test('a transcript that crosses with Stop does not leave the microphone deaf', async () => {
    const { session, socket, feed } = await connected({ voiceInterrupts: false });
    feed(500);
    feed(600, 0.2);
    feed(800);
    session.interrupt();
    socket.json({ type: 'transcript', turn: 1, text: 'Hi', language: 'en-IN', stt_ms: 300 });
    socket.json({ type: 'interrupted', turn: 1 });
    feed(200, 0.2);
    assert.equal(socket.log.at(-1), 'audio');
  });

  test('Stop discards what was said, speaking on does not', async () => {
    const { session, socket, feed } = await connected();
    const interrupts = () => socket.sent.filter(({ type }) => type === 'interrupt');
    feed(500);
    feed(600, 0.2);
    feed(800);
    feed(600, 0.2);
    assert.deepEqual(interrupts(), [{ type: 'interrupt' }]);
    feed(800);
    session.interrupt();
    assert.deepEqual(interrupts().at(-1), { type: 'interrupt', discard: true });
  });

  test('a conversation continued elsewhere ends here and releases the microphone', async () => {
    const { socket, audio, phases, problems } = await connected();
    socket.json({ type: 'error', code: 'REPLACED', message: 'Continued elsewhere', fatal: true });
    assert.equal(phases.at(-1), 'idle');
    assert.equal(audio.closed, true);
    assert.deepEqual(problems, ['Continued elsewhere']);
    assert.equal(FakeSocket.all.length, 1);
  });

  test('an answer cut off by the end of the call is closed', async () => {
    for (const cut of [({ session }) => session.end(), ({ socket }) => socket.onclose({ code: 1006 })]) {
      const world = await connected({ withMicrophone: false });
      startAnswer(world.socket, 1);
      cut(world);
      assert.deepEqual(world.messages.at(-1), { type: 'interrupted', turn: 1, audible: true });
    }
  });

  test('an agent that must not be interrupted by voice keeps talking', async () => {
    const { socket, feed, audio } = await connected({ voiceInterrupts: false });
    feed(500);
    startAnswer(socket, 1);
    feed(1500, 0.3);
    assert.equal(audio.sounds[0].stopped, false);
    assert.deepEqual(socket.log, ['start']);
  });

  test('muting in the middle of a sentence sends what was said', async () => {
    const { session, socket, feed, phases } = await connected();
    feed(500);
    feed(500, 0.2);
    session.setMuted(true);
    assert.deepEqual(socket.log, ['start', 'audio', 'end_of_utterance']);
    socket.json({ type: 'no_speech' });
    assert.equal(phases.at(-1), 'muted');
    feed(1000, 0.2);
    assert.equal(socket.log.length, 3, 'nothing is sent while muted');
    session.setMuted(false);
    assert.equal(phases.at(-1), 'listening');
  });

  test('an error for one turn is reported and the conversation goes on', async () => {
    const { session, socket, phases, problems, messages } = await connected({ withMicrophone: false });
    session.sendText('hello');
    socket.json({ type: 'agent_text', turn: 1, delta: 'Let me' });
    socket.json({ type: 'error', code: 'LLM_TIMEOUT', message: 'The model took too long', fatal: false });
    assert.deepEqual(problems, ['The model took too long']);
    assert.deepEqual(messages.at(-1), { type: 'interrupted', turn: 1 }, 'the unfinished answer is closed');
    assert.equal(phases.at(-1), 'typing');
  });

  test('audio that cannot be decoded is skipped', async () => {
    const { session, socket, phases } = await connected({ withMicrophone: false });
    const silenced = mock.method(console, 'error', () => {});
    session.sendText('hello');
    socket.json({ type: 'audio', turn: 1, seq: 0, text: 'Hi' });
    socket.onmessage({ data: new ArrayBuffer(10) });
    silenced.mock.restore();
    assert.equal(phases.at(-1), 'thinking');
    socket.json({ type: 'turn_end', turn: 1, text: 'Hi', metrics: {} });
    assert.equal(phases.at(-1), 'typing');
  });

  test('a dropped connection releases the microphone and is reported once', async () => {
    const { socket, audio, phases, problems, session } = await connected();
    socket.onclose({ code: 1006 });
    socket.onclose({ code: 1006 });
    assert.equal(phases.at(-1), 'lost');
    assert.equal(audio.closed, true);
    assert.deepEqual(problems, ['The connection to the server was lost.']);
    assert.equal(session.conversationId, 'c1', 'kept so the page can carry on');
  });

  test('an expired token is renewed once, transparently', async () => {
    const { session, tokens, phases } = harness();
    const starting = session.start({ agentId: 'a1', language: 'auto', withMicrophone: false });
    await settle();
    FakeSocket.all[0].open();
    FakeSocket.all[0].json({ type: 'error', code: 'UNAUTHORIZED', message: 'Expired', fatal: true });
    await settle();
    FakeSocket.all[1].open();
    assert.equal(FakeSocket.all[1].sent[0].token, 'renewed');
    FakeSocket.all[1].json({ type: 'ready', conversation_id: 'c1', agent: {} });
    await starting;
    assert.deepEqual(tokens, ['current', 'renewed']);
    assert.equal(phases.at(-1), 'typing');
  });

  test('a refused microphone ends the attempt before any connection is made', async () => {
    const { session, phases, audio } = harness({ microphoneError: new Error('denied') });
    await assert.rejects(session.start({ agentId: 'a1', language: 'auto', withMicrophone: true }), /denied/);
    assert.equal(FakeSocket.all.length, 0);
    assert.equal(phases.at(-1), 'idle');
    assert.equal(audio.closed, true);
  });

  test('hanging up while connecting settles quietly', async () => {
    const { session, phases } = harness();
    const starting = session.start({ agentId: 'a1', language: 'auto', withMicrophone: false });
    await settle();
    session.end();
    assert.equal(await starting, null);
    assert.equal(phases.at(-1), 'idle');
  });

  test('hanging up says goodbye to the server', async () => {
    const { session, socket, problems } = await connected({ withMicrophone: false });
    session.end();
    assert.equal(socket.sent.at(-1).type, 'stop');
    socket.onclose({ code: 1000 });
    assert.deepEqual(problems, []);
  });
});

/** The server starts answering out loud. */
function startAnswer(socket, turn) {
  socket.json({ type: 'agent_text', turn, delta: 'Hello.' });
  socket.speak(turn, 5);
}

describe('phaseOf', () => {
  const open = {
    connection: 'open',
    microphone: 'on',
    userSpeaking: false,
    awaitingReply: false,
    replying: false,
    playing: false,
  };

  test('puts the person first, then the voice, then the wait', () => {
    assert.equal(phaseOf(open), 'listening');
    assert.equal(phaseOf({ ...open, awaitingReply: true }), 'thinking');
    assert.equal(phaseOf({ ...open, awaitingReply: true, playing: true }), 'speaking');
    assert.equal(phaseOf({ ...open, playing: true, userSpeaking: true }), 'hearing');
    assert.equal(phaseOf({ ...open, microphone: 'muted' }), 'muted');
    assert.equal(phaseOf({ ...open, connection: 'lost', playing: true }), 'lost');
  });
});

describe('Transcript', () => {
  const texts = (transcript) => transcript.entries.map((e) => `${e.role}: ${e.text} (${e.status})`);

  test('streams the answer, then replaces it with the final text', () => {
    const transcript = new Transcript(() => {});
    transcript.apply({ type: 'transcript', turn: 1, text: 'నమస్తే', language: 'te-IN', stt_ms: 200 });
    transcript.apply({ type: 'agent_text', turn: 1, delta: 'నమ' });
    transcript.apply({ type: 'agent_text', turn: 1, delta: 'స్తే.' });
    assert.deepEqual(texts(transcript), ['customer: నమస్తే (done)', 'agent: నమస్తే. (streaming)']);
    transcript.apply({ type: 'turn_end', turn: 1, text: 'నమస్తే!', metrics: { total_ms: 900 } });
    assert.equal(transcript.entries[1].text, 'నమస్తే!');
    assert.equal(transcript.entries[1].metrics.total_ms, 900);
  });

  test('typed text appears at once and is not repeated when the server echoes it', () => {
    const transcript = new Transcript(() => {});
    transcript.addTyped('What are your hours?');
    transcript.apply({ type: 'transcript', turn: 1, text: 'What are your hours?', language: 'en-IN' });
    assert.deepEqual(texts(transcript), ['customer: What are your hours? (done)']);
    assert.equal(transcript.entries[0].turn, 1);
  });

  test('marks an interrupted answer and ignores its late text', () => {
    const transcript = new Transcript(() => {});
    transcript.apply({ type: 'agent_text', turn: 1, delta: 'We open' });
    transcript.apply({ type: 'interrupted', turn: 1 });
    transcript.apply({ type: 'agent_text', turn: 1, delta: ' at nine' });
    assert.deepEqual(texts(transcript), ['agent: We open (interrupted)']);
  });

  test('marks a complete answer as interrupted only if it was still being heard', () => {
    const transcript = new Transcript(() => {});
    transcript.apply({ type: 'agent_text', turn: 1, delta: 'We open at nine.' });
    transcript.apply({ type: 'turn_end', turn: 1, text: 'We open at nine.' });
    transcript.apply({ type: 'interrupted', turn: 1 });
    assert.equal(transcript.entries[0].status, 'done');
    transcript.apply({ type: 'interrupted', turn: 1, audible: true });
    assert.equal(transcript.entries[0].status, 'interrupted');
  });

  test('turn numbers may restart after a reconnect', () => {
    const transcript = new Transcript(() => {});
    transcript.apply({ type: 'agent_text', turn: 1, delta: 'First' });
    transcript.newConnection();
    transcript.apply({ type: 'agent_text', turn: 1, delta: 'Second' });
    assert.deepEqual(texts(transcript), ['agent: First (interrupted)', 'agent: Second (streaming)']);
    assert.notEqual(transcript.entries[0].id, transcript.entries[1].id);
  });
});
