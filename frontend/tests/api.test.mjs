import assert from 'node:assert/strict';
import { describe, test } from 'node:test';

import { Api } from '../js/api.js';
import { SessionStore } from '../js/session.js';

class FakeStorage {
  items = new Map();
  getItem(key) {
    return this.items.get(key) ?? null;
  }
  setItem(key, value) {
    this.items.set(key, value);
  }
  removeItem(key) {
    this.items.delete(key);
  }
}

const tokens = (name, seconds = 3600) => ({
  access_token: `access-${name}`,
  refresh_token: `refresh-${name}`,
  expires_in_seconds: seconds,
});

/** `routes` maps "METHOD /path" to a function of (token, body) returning [status, body]. */
function setup(routes, { signedInAs = tokens('old'), remember = false } = {}) {
  const tab = new FakeStorage();
  const device = new FakeStorage();
  const session = new SessionStore(tab, device);
  if (signedInAs) session.save(signedInAs, remember);
  const calls = [];
  let signedOut = 0;
  const fetch = async (url, { method, headers, body }) => {
    const route = `${method} ${url.replace('/api/v1', '')}`;
    const token = headers.Authorization?.replace('Bearer ', '');
    calls.push(`${route} ${token ?? '-'}`);
    const [status, answer] = routes[route](token, body && JSON.parse(body));
    return { status, text: async () => (typeof answer === 'string' ? answer : JSON.stringify(answer)) };
  };
  const api = new Api(session, () => (signedOut += 1), { fetch, Request: null });
  return { api, session, calls, tab, device, signedOut: () => signedOut };
}

const onlyNew = (token) =>
  token === 'access-new' ? [200, ['ok']] : [401, { detail: { code: 'UNAUTHORIZED', message: 'Expired' } }];

describe('Api', () => {
  test('renews a rejected token once and repeats the request', async () => {
    const { api, session, calls } = setup({
      'GET /things': onlyNew,
      'POST /auth/refresh': (_, body) => [200, tokens(body.refresh_token === 'refresh-old' ? 'new' : 'bad')],
    });
    assert.deepEqual(await api.get('/things'), ['ok']);
    assert.deepEqual(calls, ['GET /things access-old', 'POST /auth/refresh -', 'GET /things access-new']);
    assert.equal(session.read().accessToken, 'access-new');
  });

  test('renews before sending when the token is about to expire', async () => {
    const { api, calls } = setup(
      { 'GET /things': onlyNew, 'POST /auth/refresh': () => [200, tokens('new')] },
      { signedInAs: tokens('old', 30) },
    );
    await api.get('/things');
    assert.deepEqual(calls, ['POST /auth/refresh -', 'GET /things access-new']);
  });

  test('simultaneous requests share one renewal', async () => {
    const { api, calls } = setup({ 'GET /things': onlyNew, 'POST /auth/refresh': () => [200, tokens('new')] });
    await Promise.all([api.get('/things'), api.get('/things'), api.get('/things')]);
    assert.equal(calls.filter((call) => call.includes('refresh')).length, 1);
  });

  test('signs out when the renewal is refused, without trying forever', async () => {
    const { api, session, calls, signedOut } = setup({
      'GET /things': onlyNew,
      'POST /auth/refresh': () => [401, { detail: { code: 'UNAUTHORIZED', message: 'No' } }],
    });
    await assert.rejects(api.get('/things'), { code: 'SIGNED_OUT' });
    assert.equal(signedOut(), 1);
    assert.equal(session.read(), null);
    assert.equal(calls.length, 2);
  });

  test('keeps the session when the server is only temporarily broken', async () => {
    const { api, session, signedOut } = setup({
      'GET /things': onlyNew,
      'POST /auth/refresh': () => [503, '<html>Bad gateway</html>'],
    });
    await assert.rejects(api.get('/things'), { status: 503 });
    assert.equal(signedOut(), 0);
    assert.equal(session.read().refreshToken, 'refresh-old');
  });

  test('a token that is refused even after renewal is an error, not a loop', async () => {
    const { api, calls } = setup({
      'GET /things': () => [401, { detail: { code: 'UNAUTHORIZED', message: 'Never' } }],
      'POST /auth/refresh': () => [200, tokens('new')],
    });
    await assert.rejects(api.get('/things'), { status: 401 });
    assert.equal(calls.length, 3);
  });

  test('turns every kind of failure into a readable message', async () => {
    const { api } = setup({
      'POST /domain': () => [409, { detail: { code: 'CONFLICT', message: 'That name is taken' } }],
      'POST /fields': () => [422, { detail: [{ loc: ['body', 'workspace_name'], msg: 'Field required', type: 'missing' }] }],
      'POST /crash': () => [500, 'Internal Server Error'],
      'POST /proxy': () => [413, '<html>'],
      'DELETE /gone': () => [204, ''],
    });
    await assert.rejects(api.post('/domain'), { code: 'CONFLICT', message: 'That name is taken' });
    await assert.rejects(api.post('/fields'), { message: 'Workspace name: Field required.' });
    await assert.rejects(api.post('/crash'), { message: /went wrong on the server/ });
    await assert.rejects(api.post('/proxy'), { message: /too large/ });
    assert.equal(await api.delete('/gone'), null);
  });

  test('reports a dead network as such', async () => {
    const { session } = setup({});
    const api = new Api(session, () => {}, {
      fetch: async () => {
        throw new TypeError('Failed to fetch');
      },
      Request: null,
    });
    await assert.rejects(api.get('/things'), { code: 'OFFLINE' });
  });
});

describe('SessionStore', () => {
  test('keeps tokens in the tab unless asked to stay signed in, also after renewal', async () => {
    for (const remember of [false, true]) {
      const { api, tab, device } = setup(
        { 'GET /things': onlyNew, 'POST /auth/refresh': () => [200, tokens('new')] },
        { remember },
      );
      await api.get('/things');
      assert.equal(tab.items.size, remember ? 0 : 1);
      assert.equal(device.items.size, remember ? 1 : 0);
    }
  });
});
