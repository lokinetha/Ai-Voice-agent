/** Pieces used by more than one view. */

import { button, field, h, icon, problem, show } from '../dom.js';
import { textLanguage } from '../format.js';

/** Languages an agent can be set up for. */
export const AGENT_LANGUAGES = [
  ['en-IN', 'English'],
  ['te-IN', 'Telugu'],
];

/** Languages a person can speak: detected automatically or fixed. */
export const SPOKEN_LANGUAGES = [['auto', 'Auto-detect'], ...AGENT_LANGUAGES];

export async function listAgents({ api, workspace }) {
  const agents = await api.get(`/agents/workspace/${encodeURIComponent(workspace.id)}`);
  return agents
    .filter(({ status }) => status !== 'ARCHIVED')
    .sort((a, b) => b.created_at.localeCompare(a.created_at));
}

/** A titled part of a page. `panel` gives it a surface of its own. */
export function section(id, title, { panel = false }, ...children) {
  return h(
    'section',
    { class: panel ? 'panel' : null, 'aria-labelledby': id },
    h('h2', { id }, title),
    children,
  );
}

/** One line of a conversation: who said it, what was said and an optional note below. */
export function messageBubble({ role, name, text, note }) {
  const body = h('p', { class: 'message__text', lang: textLanguage(text) }, text);
  const footer = h('p', { class: 'message__note' }, note);
  const element = h(
    'li',
    { class: `message message--${role}` },
    h('p', { class: 'message__name' }, name),
    body,
    footer,
  );
  return { element, body, footer };
}

/** Load data into `container`, offering another try when it fails. */
export async function loadInto(container, signal, load) {
  try {
    await load();
  } catch (error) {
    if (signal.aborted || error.code === 'SIGNED_OUT') return;
    show(
      container,
      problem(error.message, button('Try again', { onClick: () => loadInto(container, signal, load) })),
    );
  }
}

/** Resolve after `ms`, or reject when the view is left. */
export function pause(ms, signal) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener('abort', () => {
      clearTimeout(timer);
      reject(signal.reason);
    });
  });
}

/** A file input that also accepts files dropped on it. */
export function dropArea(input, label, hint, onFiles) {
  const area = h('div', { class: 'drop' }, icon('upload'), field(label, input, hint));
  area.addEventListener('dragover', (event) => {
    event.preventDefault();
    area.classList.add('drop--over');
  });
  area.addEventListener('dragleave', () => area.classList.remove('drop--over'));
  area.addEventListener('drop', (event) => {
    event.preventDefault();
    area.classList.remove('drop--over');
    onFiles([...event.dataTransfer.files]);
  });
  return area;
}
