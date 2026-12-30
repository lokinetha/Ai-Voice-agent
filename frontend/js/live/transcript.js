/** The conversation as a list of entries, built from what the person types and the server sends. */

/**
 * @typedef {object} Entry
 * @property {number} id
 * @property {'customer'|'agent'} role
 * @property {number|null} turn
 * @property {string} text
 * @property {'streaming'|'done'|'interrupted'} status
 * @property {string|null} language
 * @property {object} metrics
 */

export class Transcript {
  /** @param {(entry: Entry) => void} onChange called for every new or changed entry */
  constructor(onChange) {
    this.onChange = onChange;
    this.entries = [];
    this.#forgetTurns();
  }

  /** Turn numbers restart with every connection; earlier entries stay but are no longer updated. */
  newConnection() {
    for (const entry of this.agentByTurn.values()) {
      if (entry.status === 'streaming') this.#update(entry, { status: 'interrupted' });
    }
    this.#forgetTurns();
  }

  clear() {
    this.entries = [];
    this.#forgetTurns();
  }

  /** Show typed text at once, before the server confirms it. */
  addTyped(text) {
    this.typed.push(this.#add({ role: 'customer', text, status: 'done' }));
  }

  /** Apply a `transcript`, `agent_text`, `turn_end` or `interrupted` message. */
  apply(message) {
    switch (message.type) {
      case 'transcript':
        this.#heard(message);
        break;
      case 'agent_text':
        this.#said(message);
        break;
      case 'turn_end':
        this.#finished(message);
        break;
      case 'interrupted':
        this.#interrupted(message);
        break;
      default:
    }
  }

  /** `audible` means the answer was still being heard, even if its text was already complete. */
  #interrupted({ turn, audible = false }) {
    this.interruptedThrough = Math.max(this.interruptedThrough, turn);
    for (const entry of this.agentByTurn.values()) {
      const cutOff = entry.status === 'streaming' || (audible && entry.turn === turn);
      if (entry.turn <= turn && cutOff) this.#update(entry, { status: 'interrupted' });
    }
  }

  #heard({ turn, text, language, stt_ms: sttMs }) {
    const index = this.typed.findIndex((entry) => entry.text === text.trim());
    if (index >= 0) {
      const [entry] = this.typed.splice(index, 1);
      this.#update(entry, { turn, language });
      return;
    }
    this.#add({ role: 'customer', turn, text, language, status: 'done', metrics: { stt_ms: sttMs } });
  }

  #said({ turn, delta }) {
    if (turn <= this.interruptedThrough) return;
    const entry = this.agentByTurn.get(turn);
    if (entry) this.#update(entry, { text: entry.text + delta });
    else this.#add({ role: 'agent', turn, text: delta, status: 'streaming' });
  }

  #finished({ turn, text, metrics }) {
    const entry = this.agentByTurn.get(turn);
    const status = turn <= this.interruptedThrough ? 'interrupted' : 'done';
    if (entry) this.#update(entry, { text: text || entry.text, metrics: metrics ?? {}, status });
    else if (text) this.#add({ role: 'agent', turn, text, status, metrics: metrics ?? {} });
  }

  #add(fields) {
    const entry = { id: this.nextId, turn: null, language: null, metrics: {}, ...fields };
    this.nextId += 1;
    this.entries.push(entry);
    if (entry.role === 'agent') this.agentByTurn.set(entry.turn, entry);
    this.onChange(entry);
    return entry;
  }

  #update(entry, changes) {
    Object.assign(entry, changes);
    this.onChange(entry);
  }

  #forgetTurns() {
    this.nextId ??= 1;
    this.agentByTurn = new Map();
    this.typed = [];
    this.interruptedThrough = 0;
  }
}
