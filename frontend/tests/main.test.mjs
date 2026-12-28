import assert from 'node:assert/strict';
import { test } from 'node:test';

import { installPage, settle } from './page.mjs';

test('switching workspace leaves an item of the old workspace', async () => {
  const document = installPage();
  const answers = {
    '/auth/me': {
      user: { email: 'owner@example.com' },
      organization: { name: 'Shop' },
      workspaces: [
        { id: 'w1', name: 'Main' },
        { id: 'w2', name: 'Second' },
      ],
    },
    '/knowledge-bases/kb1': { name: 'Prices A', description: '' },
    '/knowledge-bases/kb1/documents': [],
    '/knowledge-bases/workspace/w1': [],
    '/knowledge-bases/workspace/w2': [],
  };
  const requested = [];
  globalThis.fetch = async (address) => {
    const path = address.replace('/api/v1', '');
    requested.push(path);
    return new Response(JSON.stringify(answers[path]), { status: 200 });
  };
  sessionStorage.setItem(
    'voiceforge.session',
    JSON.stringify({ accessToken: 't', refreshToken: 'r', expiresAt: Date.now() + 3_600_000 }),
  );
  location.hash = '#/knowledge/kb1';
  await import('../js/main.js');
  await settle();
  const app = document.getElementById('app');
  const heading = () => app.all(({ tagName }) => tagName === 'H1')[0].textContent;
  assert.equal(heading(), 'Prices A');

  const picker = app.all(({ attributes }) => attributes.class === 'header__workspace')[0];
  const choose = async (id) => {
    picker.value = id;
    picker.fire('change');
    await settle();
  };
  await choose('w2');
  assert.equal(location.hash, '#/knowledge');
  assert.equal(heading(), 'Knowledge');
  assert.equal(requested.at(-1), '/knowledge-bases/workspace/w2');

  await choose('w1');
  assert.equal(requested.at(-1), '/knowledge-bases/workspace/w1', 'a list is loaded again in place');
});
