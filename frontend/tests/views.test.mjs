import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, test } from 'node:test';

import { installPage, settle } from './page.mjs';

const document = installPage();
const knowledge = await import('../js/views/knowledge.js');
const talk = await import('../js/views/talk.js');

const texts = (element, className) =>
  element.all(({ attributes }) => attributes.class === className).map(({ textContent }) => textContent);

describe('Knowledge base', () => {
  let page;
  let uploads;

  beforeEach(async () => {
    const leaving = new AbortController();
    const signingOut = new AbortController();
    const toasts = [];
    uploads = [];
    const root = document.createElement('div');
    knowledge.mount(root, {
      api: {
        get: async (path) => (path.endsWith('/documents') ? [] : { name: 'Prices', description: '' }),
        upload: (path, form) =>
          new Promise((resolve, reject) => uploads.push({ name: form.get('file').name, resolve, reject })),
      },
      signal: leaving.signal,
      signedOut: signingOut.signal,
      toast: (text) => toasts.push(text),
      detail: 'kb1',
    });
    await settle();
    const input = root.all(({ attributes }) => attributes.type === 'file')[0];
    input.files = ['a.txt', 'b.txt', 'c.txt'].map((name) => new File(['x'], name));
    input.fire('change');
    await settle();
    page = { root, leaving, signingOut, toasts };
  });

  test('files still waiting are uploaded after the page is left; a failure is reported', async () => {
    assert.deepEqual(uploads.map(({ name }) => name), ['a.txt'], 'one at a time');
    page.leaving.abort();
    uploads[0].resolve();
    await settle();
    uploads[1].reject(new Error('That file is too large.'));
    await settle();
    uploads[2]?.resolve();
    await settle();
    assert.deepEqual(uploads.map(({ name }) => name), ['a.txt', 'b.txt', 'c.txt']);
    assert.deepEqual(page.toasts, ['b.txt was not uploaded. That file is too large.']);
  });

  test('files still waiting are not sent once the person has signed out', async () => {
    page.leaving.abort();
    page.signingOut.abort();
    uploads[0].reject(new Error('Signed out'));
    await settle();
    assert.equal(uploads.length, 1);
    assert.deepEqual(page.toasts, []);
  });
});

describe('Talk', () => {
  const agent = (id, name, status = 'PUBLISHED') => ({
    id,
    name,
    status,
    created_at: '2026-01-01',
    runtime_config: { barge_in_enabled: true },
  });
  const agents = [agent('asha', 'Asha', 'ARCHIVED'), agent('bala', 'Bala')];
  let root;
  let close;
  let leaving;
  let socket;
  let locks;
  let recordings;

  class FakeSocket {
    static OPEN = 1;
    readyState = 1;
    sent = [];

    constructor() {
      socket = this;
      setImmediate(() => {
        this.onopen();
        this.json({ type: 'ready', conversation_id: 'c1', agent: {} });
      });
    }

    send(data) {
      this.sent.push(JSON.parse(data));
    }

    json(message) {
      this.onmessage({ data: JSON.stringify(message) });
    }

    close() {}
  }

  const node = () => ({ connect: (next) => next, disconnect() {}, port: { postMessage() {} } });

  async function open(requested) {
    root = document.createElement('div');
    leaving = new AbortController();
    close = talk.mount(root, {
      api: { get: async () => agents, accessToken: async () => 'token' },
      workspace: { id: 'w1' },
      signal: leaving.signal,
      query: new URLSearchParams(requested ? { agent: requested } : {}),
    });
    await settle();
  }

  async function type(text) {
    root.all(({ attributes }) => attributes['aria-label'] === 'Message')[0].value = text;
    root.all(({ tagName }) => tagName === 'FORM')[0].fire('submit');
    await settle();
  }

  const phase = () => root.all(({ tagName }) => tagName === 'SECTION')[0].dataset.phase;

  beforeEach(() => {
    locks = [];
    recordings = [];
    globalThis.WebSocket = FakeSocket;
    globalThis.AudioWorkletNode = class {
      constructor() {
        Object.assign(this, node());
      }
    };
    globalThis.AudioContext = class {
      audioWorklet = { addModule: async () => {} };
      createAnalyser = node;
      createMediaStreamSource = node;
      resume = async () => {};
      close() {}
    };
    Object.defineProperty(navigator, 'wakeLock', {
      configurable: true,
      value: {
        async request() {
          const lock = { released: false, release: () => (lock.released = true) };
          locks.push(lock);
          return lock;
        },
      },
    });
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: {
        async getUserMedia() {
          const track = { live: true, stop: () => (track.live = false) };
          recordings.push(track);
          return { getTracks: () => [track], getAudioTracks: () => [track] };
        },
      },
    });
  });

  afterEach(() => {
    leaving.abort();
    close();
  });

  test('says so when the agent asked for is not available', async () => {
    await open('asha');
    assert.match(texts(root, 'notice notice--problem').join(), /archived or not available/);
    await open('bala');
    assert.deepEqual(texts(root, 'notice notice--problem'), []);
    await open();
    assert.deepEqual(texts(root, 'notice notice--problem'), []);
  });

  test('pressing "Turn on microphone" twice opens one recording, which ends with the call', async () => {
    await open();
    await type('hello');
    const control = root.control('Turn on microphone');
    control.fire('click');
    assert.equal(control.textContent, 'Turning on microphone…');
    control.fire('click');
    await settle();
    assert.equal(control.textContent, 'Mute microphone');
    root.control('End conversation').fire('click');
    assert.deepEqual(recordings.map(({ live }) => live), [false]);
  });

  test('keeps the screen on again when the person returns to the page during a call', async () => {
    await open();
    await type('hello');
    const held = () => locks.filter(({ released }) => !released).length;
    assert.equal(held(), 1);
    document.fire('visibilitychange');
    await settle();
    assert.equal(locks.length, 1, 'still held, so not asked for again');

    locks[0].released = true;
    document.visibilityState = 'hidden';
    document.fire('visibilitychange');
    await settle();
    assert.equal(held(), 0);
    document.visibilityState = 'visible';
    document.fire('visibilitychange');
    await settle();
    assert.equal(held(), 1);

    root.control('End conversation').fire('click');
    document.fire('visibilitychange');
    await settle();
    assert.equal(held(), 0, 'not after the call');
  });

  test('an answer cut off by hanging up is marked as interrupted', async () => {
    await open();
    await type('hello');
    socket.json({ type: 'agent_text', turn: 1, delta: 'We open' });
    assert.deepEqual(texts(root, 'message__note').at(-1), 'Answering…');
    root.control('End conversation').fire('click');
    assert.deepEqual(texts(root, 'message__note').at(-1), 'Interrupted');
  });

  test('a conversation continued elsewhere is over here: no reconnecting', async () => {
    await open();
    await type('hello');
    const before = socket;
    const message = 'This conversation was continued in another window.';
    socket.json({ type: 'error', code: 'REPLACED', message, fatal: true });
    await settle();
    assert.equal(phase(), 'idle');
    assert.deepEqual(texts(root, 'notice notice--problem'), [message]);
    root.control('Start conversation').fire('click');
    await settle();
    assert.notEqual(socket, before);
    assert.equal(socket.sent[0].conversation_id, null, 'a new conversation');
  });
});
