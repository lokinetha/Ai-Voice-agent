/**
 * Small helpers for building the page. Text always goes in as text nodes, never as HTML, so
 * nothing a server, document or caller says can become markup.
 */

const SVG = 'http://www.w3.org/2000/svg';

/**
 * Create an element. Properties named `on…` are event listeners; `true` sets an empty attribute;
 * `null`, `undefined` and `false` are skipped, for attributes and children alike.
 * @returns {HTMLElement}
 */
export function h(tag, properties, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(properties ?? {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith('on')) element.addEventListener(name.slice(2).toLowerCase(), value);
    else if (name === 'value') element.value = value;
    else element.setAttribute(name, value === true ? '' : value);
  }
  element.append(...present(children));
  return element;
}

const present = (children) =>
  children.flat().filter((child) => child !== null && child !== undefined && child !== false);

/** Replace everything inside `parent`. */
export function show(parent, ...children) {
  parent.replaceChildren(...present(children));
}

// Drawn on a 24×24 grid with a 1.75 stroke.
const ICONS = {
  mic: 'M12 3a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M8.5 21h7',
  micOff:
    'M9 9v2a3 3 0 0 0 4.6 2.5M15 10V6a3 3 0 0 0-5.7-1.3M5.5 11a6.5 6.5 0 0 0 10 5.5M18.3 13a6.4 6.4 0 0 0 .2-2M12 17.5V21M8.5 21h7M4 4l16 16',
  hangUp:
    'M3.5 14.5c-.8-1-.7-2.6.3-3.6C6 8.9 9 8 12 8s6 .9 8.2 2.9c1 1 1.1 2.6.3 3.6l-1 1.2c-.5.5-1.2.6-1.8.3l-2.4-1.3c-.5-.3-.8-.8-.8-1.4v-1.2a10.5 10.5 0 0 0-5 0v1.2c0 .6-.3 1.1-.8 1.4L6.3 16c-.6.3-1.3.2-1.8-.3z',
  talk: 'M4 5h16v11H10l-4 4v-4H4zM8.5 9.500h7M8.5 12.500h4',
  agents: 'M12 4a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM4.5 20c.6-3.7 3.7-5.5 7.5-5.500s6.9 1.8 7.5 5.5',
  knowledge: 'M12 6.500C10 5 7 4.5 4 4.500v13c3 0 6 .5 8 2 2-1.5 5-2 8-2v-13c-3 0-6 .5-8 2zM12 6.500v13',
  clone: 'M8.5 8.500V4h11.500v11.500h-4.500M4 8.500h11.500V20H4z',
  history: 'M4.5 8.500A8.2 8.2 0 1 1 3.8 12M4 4.500v4h4M12 7.500V12l3 2',
  send: 'M4 12h15M13 6l6 6-6 6',
  upload: 'M12 16V4.500M7 9l5-5 5 5M4.5 15v4.500h15V15',
  remove: 'M5 7h14M9.5 7V4.500h5V7M7 7l.8 12.500h8.400L17 7M10.3 10.500v5.500M13.7 10.500v5.5',
  archive: 'M4 5h16v4H4zM5.5 9v10h13V9M10 12.500h4',
  retry: 'M19.5 8.500A8.2 8.2 0 1 0 20.2 12M20 4.500v4h-4',
  stop: 'M7 7h10v10H7z',
  back: 'M19 12H5M11 6l-6 6 6 6',
  signOut: 'M10 4.500H5v15h5M14 8l4 4-4 4M18 12H9.5',
  alert: 'M12 4 2.8 19.500h18.400zM12 10v4.500M12 17v.2',
  done: 'M5 12.500l4.5 4.500L19 7.5',
  file: 'M6 3.500h8l4 4v13H6zM14 3.500v4h4',
};

/** A decorative line icon in the current text colour. */
export function icon(name) {
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(SVG, 'path');
  path.setAttribute('d', ICONS[name]);
  svg.append(path);
  return svg;
}

/** A button with an optional icon. `look` is a CSS modifier: primary, quiet or danger. */
export function button(label, { look, iconName, ...properties } = {}) {
  return h(
    'button',
    { type: 'button', class: look ? `button button--${look}` : 'button', ...properties },
    iconName && icon(iconName),
    h('span', null, label),
  );
}

/** A labelled form control. `hint` explains what to enter. */
export function field(label, control, hint) {
  const id = control.id || `field-${(field.count = (field.count ?? 0) + 1)}`;
  control.id = id;
  const hintId = `${id}-hint`;
  if (hint) control.setAttribute('aria-describedby', hintId);
  return h(
    'div',
    { class: 'field' },
    h('label', { for: id }, label),
    control,
    hint && h('p', { class: 'hint', id: hintId }, hint),
  );
}

export function select(options, value, properties) {
  const element = h(
    'select',
    properties,
    options.map(([optionValue, label]) => h('option', { value: optionValue }, label)),
  );
  if (value !== undefined && options.some(([optionValue]) => optionValue === value)) {
    element.value = value;
  }
  return element;
}

/** A problem the person can act on; announced by screen readers when it appears. */
export function problem(message, ...actions) {
  return h(
    'div',
    { class: 'notice notice--problem', role: 'alert' },
    icon('alert'),
    h('div', null, h('p', null, message), present(actions).length > 0 && h('div', { class: 'row' }, actions)),
  );
}

export const loading = (text) => h('p', { class: 'loading', role: 'status' }, text);

/** Run `task` with `control` disabled, so one press sends one request. */
export async function whileBusy(control, task) {
  const hadFocus = document.activeElement === control;
  control.disabled = true;
  try {
    return await task();
  } finally {
    control.disabled = false;
    // Browsers drop the focus of a disabled control; give it back unless it has moved on.
    if (hadFocus && document.activeElement === document.body) control.focus();
  }
}

/** Ask before something that is hard to undo. Resolves to true when confirmed. */
export function confirmAction({ title, text, action }) {
  return new Promise((resolve) => {
    const dialog = h(
      'dialog',
      { class: 'dialog', 'aria-labelledby': 'dialog-title', onClose: () => finish() },
      h('h2', { id: 'dialog-title' }, title),
      h('p', null, text),
      h(
        'form',
        { method: 'dialog', class: 'row row--end' },
        h('button', { class: 'button', value: 'cancel' }, 'Cancel'),
        h('button', { class: 'button button--danger', value: 'confirm' }, action),
      ),
    );
    const finish = () => {
      dialog.remove();
      resolve(dialog.returnValue === 'confirm');
    };
    document.body.append(dialog);
    dialog.showModal();
  });
}
