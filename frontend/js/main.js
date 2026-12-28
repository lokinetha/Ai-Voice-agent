import { Api } from './api.js';
import { button, h, icon, loading, problem, select, show } from './dom.js';
import { SessionStore } from './session.js';
import * as agents from './views/agents.js';
import * as auth from './views/auth.js';
import * as clone from './views/clone.js';
import * as history from './views/history.js';
import * as knowledge from './views/knowledge.js';
import * as talk from './views/talk.js';

const ROUTES = {
  talk: { label: 'Talk', view: talk },
  agents: { label: 'Agents', view: agents },
  knowledge: { label: 'Knowledge', view: knowledge },
  clone: { label: 'Clone', view: clone },
  history: { label: 'History', view: history },
};
const WORKSPACE_KEY = 'voiceforge.workspace';

const app = document.getElementById('app');
const session = new SessionStore();
const api = new Api(session, () => showSignIn('Your session has ended. Sign in again.'));

/** Ends the current view: aborts its polling and closes its live conversation. */
let leaveView = () => {};
/** Set while someone is signed in: {user, workspace, main, links, signingOut}. */
let shell = null;

// ── Signed out ─────────────────────────────────────────────

function showSignIn(message) {
  leaveView();
  leaveView = () => {};
  shell?.signingOut.abort();
  shell = null;
  document.title = 'Sign in – VoiceForge';
  delete document.body.dataset.view;
  auth.mount(app, { api, onSignedIn: start, message });
}

// ── Signed in ──────────────────────────────────────────────

async function start() {
  show(app, loading('Loading…'));
  let account;
  try {
    account = await api.get('/auth/me');
  } catch (error) {
    if (error.code !== 'SIGNED_OUT') {
      show(app, h('main', { class: 'page' }, problem(error.message, button('Try again', { onClick: start }))));
    }
    return;
  }
  if (account.workspaces.length === 0) {
    show(
      app,
      h(
        'main',
        { class: 'page' },
        problem(
          'Your organization has no workspace yet. Ask an administrator to create one.',
          button('Sign out', { onClick: signOut }),
        ),
      ),
    );
    return;
  }
  buildShell(account);
  openRoute();
}

function signOut() {
  session.clear();
  showSignIn();
}

function buildShell({ user, organization, workspaces }) {
  const remembered = localStorage.getItem(WORKSPACE_KEY);
  const workspace = workspaces.find(({ id }) => id === remembered) ?? workspaces[0];
  const main = h('main', { id: 'main', tabindex: '-1' });
  const links = Object.fromEntries(
    Object.entries(ROUTES).map(([name, { label }]) => [
      name,
      h('a', { class: 'nav__link', href: `#/${name}` }, icon(name), h('span', null, label)),
    ]),
  );
  const workspacePicker =
    workspaces.length > 1 &&
    select(
      workspaces.map(({ id, name }) => [id, name]),
      workspace.id,
      {
        class: 'header__workspace',
        'aria-label': 'Workspace',
        onChange: ({ target }) => {
          localStorage.setItem(WORKSPACE_KEY, target.value);
          shell.workspace = workspaces.find(({ id }) => id === target.value);
          // An item in the address belongs to the workspace that was left.
          const section = location.hash.match(/^#\/?[^/?]*/)?.[0] ?? '';
          if (section === location.hash) openRoute();
          else location.replace(section); // "hashchange" opens it
        },
      },
    );
  shell = { user, workspace, main, links, signingOut: new AbortController() };
  show(
    app,
    h('a', { class: 'skip-link', href: '#main', onClick: skipToMain }, 'Skip to content'),
    h(
      'header',
      { class: 'header' },
      h('a', { class: 'brand', href: '#/talk' }, brandMark(), h('span', null, 'VoiceForge')),
      h('nav', { class: 'nav', 'aria-label': 'Main' }, Object.values(links)),
      h(
        'div',
        { class: 'header__account' },
        workspacePicker,
        h('span', { class: 'header__organization', title: user.email }, organization.name),
        h(
          'button',
          {
            type: 'button',
            class: 'icon-button',
            'aria-label': `Sign out ${user.email}`,
            title: 'Sign out',
            onClick: signOut,
          },
          icon('signOut'),
        ),
      ),
    ),
    main,
  );
}

const brandMark = () => h('img', { class: 'brand__mark', src: '/favicon.svg', alt: '', width: '28', height: '28' });

function skipToMain(event) {
  // The address after # belongs to the router.
  event.preventDefault();
  shell.main.focus();
}

/** Show the view named in the address: #/name/detail?key=value */
function openRoute() {
  if (!shell) return;
  leaveView();
  const [path, query] = location.hash.replace(/^#\/?/, '').split('?');
  const [requested, detail] = path.split('/');
  const name = Object.hasOwn(ROUTES, requested) ? requested : 'talk';
  const { label, view } = ROUTES[name];
  for (const [linkName, link] of Object.entries(shell.links)) {
    if (linkName === name) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  document.title = `${label} – VoiceForge`;
  document.body.dataset.view = name;

  const leaving = new AbortController();
  // A fresh container per visit: a slow answer to an earlier visit lands in a detached one.
  const container = h('div', { class: `view view--${name}` });
  show(shell.main, container);
  window.scrollTo(0, 0);
  const close = view.mount(container, {
    api,
    workspace: shell.workspace,
    signal: leaving.signal,
    signedOut: shell.signingOut.signal,
    toast,
    navigate: (hash) => {
      location.hash = hash;
    },
    detail: detail ? decodeURIComponent(detail) : null,
    query: new URLSearchParams(query),
  });
  leaveView = () => {
    leaving.abort();
    close?.();
  };
}

function toast(text, iconName = 'done') {
  const message = h('p', { class: 'toast' }, icon(iconName), h('span', null, text));
  document.getElementById('toasts').append(message);
  setTimeout(() => message.remove(), 5000);
}

window.addEventListener('hashchange', () => {
  openRoute();
  shell?.main.focus({ preventScroll: true });
});

if (session.read()) start();
else showSignIn();
