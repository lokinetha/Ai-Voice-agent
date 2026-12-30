/** Just enough of a browser page to mount a view in Node: elements, events and storage. */

class FakeElement extends EventTarget {
  constructor(tag) {
    super();
    this.tagName = tag.toUpperCase();
    this.childNodes = [];
    this.parent = null;
    this.attributes = {};
    this.dataset = {};
    this.style = {};
    this.disabled = false;
    this.hidden = false;
  }

  get children() {
    return this.childNodes.filter((node) => node instanceof FakeElement);
  }

  get childElementCount() {
    return this.children.length;
  }

  get firstElementChild() {
    return this.children[0];
  }

  get textContent() {
    return this.childNodes.map((node) => node.textContent ?? node).join('');
  }

  set textContent(text) {
    this.replaceChildren(text);
  }

  get value() {
    if (this.chosen === undefined && this.tagName === 'SELECT') return this.children[0].value;
    return this.chosen ?? '';
  }

  set value(value) {
    this.chosen = value;
  }

  get classList() {
    return { add() {}, remove() {}, toggle() {} };
  }

  setAttribute(name, value) {
    this.attributes[name] = value;
  }

  removeAttribute(name) {
    delete this.attributes[name];
  }

  append(...nodes) {
    for (const node of nodes) if (node instanceof FakeElement) node.parent = this;
    this.childNodes.push(...nodes);
  }

  replaceChildren(...nodes) {
    this.childNodes = [];
    this.append(...nodes);
  }

  remove() {
    if (this.parent) this.parent.childNodes = this.parent.childNodes.filter((node) => node !== this);
  }

  focus() {}

  getContext() {
    return new Proxy({}, { get: () => () => {}, set: () => true });
  }

  /** Every element below this one for which `test` holds. */
  all(test) {
    return this.children.flatMap((child) => [...(test(child) ? [child] : []), ...child.all(test)]);
  }

  /** The button or link with this text. */
  control(text) {
    const found = this.all(({ tagName, textContent }) => /^(BUTTON|A)$/.test(tagName) && textContent === text);
    if (found.length !== 1) throw new Error(`${found.length} controls named "${text}"`);
    return found[0];
  }

  fire(type) {
    this.dispatchEvent(new Event(type, { cancelable: true }));
  }
}

function storage() {
  const items = new Map();
  return {
    getItem: (key) => items.get(key) ?? null,
    setItem: (key, value) => items.set(key, String(value)),
    removeItem: (key) => items.delete(key),
  };
}

/** Install the globals the page's modules use; returns the fake document. */
export function installPage() {
  const document = new FakeElement('document');
  document.body = new FakeElement('body');
  document.visibilityState = 'visible';
  document.createElement = (tag) => new FakeElement(tag);
  document.createElementNS = (_, tag) => new FakeElement(tag);
  const named = {};
  document.getElementById = (id) => (named[id] ??= new FakeElement('div'));
  const window = new EventTarget();
  Object.assign(window, { isSecureContext: true, scrollTo() {} });
  const location = {
    protocol: 'http:',
    host: 'test',
    hash: '',
    replace(hash) {
      this.hash = hash;
      window.dispatchEvent(new Event('hashchange'));
    },
  };
  Object.assign(globalThis, {
    document,
    window,
    location,
    localStorage: storage(),
    sessionStorage: storage(),
    devicePixelRatio: 1,
    matchMedia: () => Object.assign(new EventTarget(), { matches: true }),
    getComputedStyle: () => ({ color: 'black' }),
    cancelAnimationFrame() {},
    ResizeObserver: class {
      observe() {}
      disconnect() {}
    },
  });
  return document;
}

/** Let everything that is ready to run finish. */
export async function settle() {
  for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setImmediate(resolve));
}
