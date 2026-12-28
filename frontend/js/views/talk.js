import { AudioEngine } from '../audio/audio-engine.js';
import { button, field, h, icon, loading, problem, select, show } from '../dom.js';
import { formatSeconds, languageName } from '../format.js';
import { LiveSession } from '../live/live-session.js';
import { Transcript } from '../live/transcript.js';
import { SPOKEN_LANGUAGES, listAgents, loadInto, messageBubble } from './shared.js';
import { VoiceLine } from './voice-line.js';

const CHOICE_KEY = 'voiceforge.talk';
/** Problems after which trying the same conversation again makes sense. */
const TEMPORARY = new Set(['CONNECTION_LOST', 'CONNECTION_FAILED', 'TIMEOUT', 'OFFLINE']);

const liveUrl = () => `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/v1/voice/live`;

export function mount(root, context) {
  const { signal, query } = context;
  show(root, h('h1', { class: 'visually-hidden' }, 'Talk'), loading('Loading agents…'));
  let screen = null;
  loadInto(root, signal, async () => {
    const agents = (await listAgents(context)).filter(({ status }) => status === 'PUBLISHED');
    if (signal.aborted) return;
    if (agents.length === 0) show(root, h('h1', { class: 'visually-hidden' }, 'Talk'), noAgents());
    else {
      const requested = query.get('agent');
      screen = new TalkScreen(root, context, agents, requested);
      if (requested && !agents.some(({ id }) => id === requested)) {
        show(
          screen.trouble,
          problem('The agent you opened is archived or not available. Choose another one.'),
        );
      }
    }
  });
  return () => screen?.close();
}

const noAgents = () =>
  h(
    'div',
    { class: 'empty empty--page' },
    h('h2', null, 'Create your first agent'),
    h('p', null, 'An agent answers in its own voice, following the instructions you give it.'),
    h(
      'div',
      { class: 'row' },
      h('a', { class: 'button button--primary', href: '#/agents' }, icon('agents'), 'Write its instructions'),
      h('a', { class: 'button', href: '#/clone' }, icon('clone'), 'Clone from recordings'),
    ),
  );

class TalkScreen {
  constructor(root, { api, signal }, agents, requestedAgent) {
    this.api = api;
    this.agents = agents;
    this.phase = 'idle';
    this.live = null;
    /** Conversation to carry on after the connection dropped. */
    this.resumeId = null;
    this.advice = null;
    this.bubbles = new Map();
    this.transcript = new Transcript((entry) => this.#showEntry(entry));
    this.line = new VoiceLine(() => this.#level());
    this.#build(root, requestedAgent);
    this.#followTranscript();
    this.#render();
    document.addEventListener(
      'keydown',
      (event) => {
        const answering = this.phase === 'speaking' || this.phase === 'thinking';
        if (event.key === 'Escape' && answering) this.live.interrupt();
      },
      { signal },
    );
    // Browsers drop the wake lock whenever the page is hidden.
    document.addEventListener(
      'visibilitychange',
      () => {
        const inCall = this.live?.state.connection === 'open';
        if (document.visibilityState === 'visible' && inCall) this.#stayAwake();
      },
      { signal },
    );
  }

  close() {
    this.live?.end();
    this.line.destroy();
    this.resizing.disconnect();
    this.#allowSleep();
  }

  get agent() {
    return this.agents.find(({ id }) => id === this.agentPicker.value);
  }

  // ── Page ─────────────────────────────────────────────────

  #build(root, requestedAgent) {
    const remembered = JSON.parse(localStorage.getItem(CHOICE_KEY) ?? '{}');
    const remember = () => {
      const choice = { agent: this.agentPicker.value, language: this.languagePicker.value };
      localStorage.setItem(CHOICE_KEY, JSON.stringify(choice));
      this.#render();
    };
    this.agentPicker = select(
      this.agents.map(({ id, name }) => [id, name]),
      requestedAgent ?? remembered.agent,
      { onChange: remember },
    );
    this.languagePicker = select(SPOKEN_LANGUAGES, remembered.language, { onChange: remember });
    this.setup = h(
      'div',
      { class: 'stage__setup' },
      field('Agent', this.agentPicker),
      field('You speak', this.languagePicker),
    );

    this.stateText = h('p', { class: 'stage__state' });
    this.hintText = h('p', { class: 'stage__hint' });
    this.you = h('span', { class: 'line__end' });
    this.other = h('span', { class: 'line__end line__end--agent' });
    this.mainButton = button('', { class: 'button stage__main', onClick: () => this.#mainAction() });
    this.micButton = button('', { class: 'button stage__side', onClick: () => this.#micAction() });
    this.stopButton = button('', { class: 'button stage__side', onClick: () => this.live.interrupt() });
    setButton(this.stopButton, 'stop', 'Stop the answer');
    this.stage = h(
      'section',
      { class: 'stage', 'aria-label': 'Call' },
      this.setup,
      h('div', { class: 'stage__words' }, this.stateText, this.hintText),
      h('div', { class: 'line' }, this.you, this.line.canvas, this.other),
      h('div', { class: 'stage__controls' }, this.mainButton, this.micButton, this.stopButton),
    );

    this.trouble = h('div', { class: 'talk__trouble' });
    this.log = h('ol', { class: 'log', tabindex: '0', 'aria-label': 'Transcript' });
    this.placeholder = h('p', { class: 'log__placeholder' }, 'What you and the agent say appears here.');
    this.input = h('input', {
      type: 'text',
      maxlength: '2000',
      autocomplete: 'off',
      enterkeyhint: 'send',
      placeholder: 'Type instead of speaking',
      'aria-label': 'Message',
    });
    this.sendButton = button('Send', { type: 'submit', look: 'primary', iconName: 'send' });
    this.announcer = h('div', { class: 'visually-hidden', role: 'log', 'aria-live': 'polite' });
    show(
      root,
      h('h1', { class: 'visually-hidden' }, 'Talk'),
      h('div', { class: 'talk__call' }, this.stage, this.trouble),
      h(
        'section',
        { class: 'chat', 'aria-label': 'Conversation' },
        this.log,
        this.placeholder,
        h(
          'form',
          {
            class: 'composer',
            onSubmit: (event) => {
              event.preventDefault();
              this.#sendTyped();
            },
          },
          this.input,
          this.sendButton,
        ),
      ),
      this.announcer,
    );
  }

  #render() {
    const { phase, agent } = this;
    const words = {
      idle: ['Ready to talk', `Start the conversation and speak. ${agent.name} answers out loud.`],
      connecting: ['Connecting', 'Allow the microphone if your browser asks.'],
      listening: ['Listening', 'Go ahead, speak.'],
      hearing: ['Hearing you', 'Pause when you are done.'],
      thinking: ['Thinking', `${agent.name} is preparing an answer.`],
      speaking: [
        `${agent.name} is speaking`,
        this.canInterruptByVoice ? 'Start talking to interrupt.' : 'Press Stop the answer to interrupt.',
      ],
      muted: ['Microphone is off', 'Unmute it to speak, or type a message.'],
      typing: ['Ready for your message', 'Type a message, or turn on the microphone.'],
      lost: ['Disconnected', 'Reconnect to carry on where you stopped.'],
    }[phase];
    this.stage.dataset.phase = phase;
    this.stateText.textContent = words[0];
    this.hintText.textContent = this.advice ?? words[1];
    this.other.textContent = agent.name;

    const microphone = this.live?.state.microphone ?? 'off';
    const open = !['idle', 'connecting', 'lost'].includes(phase);
    show(this.you, icon(open && microphone !== 'on' ? 'micOff' : 'mic'), 'You');
    this.setup.hidden = phase !== 'idle';
    this.stage.classList.toggle('stage--open', open);

    if (phase === 'idle') setButton(this.mainButton, 'mic', 'Start conversation');
    else if (phase === 'connecting') setButton(this.mainButton, 'stop', 'Cancel');
    else if (phase === 'lost') setButton(this.mainButton, 'retry', 'Reconnect');
    else setButton(this.mainButton, 'hangUp', 'End conversation');

    this.micButton.hidden = phase === 'idle' || phase === 'connecting';
    if (phase === 'lost') setButton(this.micButton, 'hangUp', 'End conversation');
    else if (this.live?.openingMicrophone) setButton(this.micButton, 'mic', 'Turning on microphone…');
    else if (microphone === 'on') setButton(this.micButton, 'micOff', 'Mute microphone');
    else setButton(this.micButton, 'mic', microphone === 'muted' ? 'Unmute microphone' : 'Turn on microphone');

    this.stopButton.hidden = !open;
    this.stopButton.classList.toggle('stage__side--off', phase !== 'speaking' && phase !== 'thinking');
    this.sendButton.disabled = phase === 'connecting';
  }

  #setPhase(next) {
    // A failed attempt to reconnect leaves the conversation where it was: lost, not over.
    const phase = next === 'idle' && this.resumeId ? 'lost' : next;
    const previous = this.phase;
    this.phase = phase;
    if (phase !== 'listening') this.advice = null;
    if (phase === 'hearing' || phase === 'speaking') show(this.trouble);
    this.#render();
    this.line.setPhase(phase);
    if (previous === 'connecting' && phase === 'listening') this.#announce('Connected. Go ahead, speak.');
    if (['connecting', 'muted', 'typing', 'lost'].includes(phase)) this.#announce(this.stateText.textContent);
  }

  #level() {
    if (!this.live) return 0;
    return this.phase === 'speaking' ? this.live.outputLevel : this.live.microphoneLevel;
  }

  // ── What the buttons do ──────────────────────────────────

  #mainAction() {
    if (this.phase === 'idle') this.#begin({ withMicrophone: true });
    else if (this.phase === 'lost') this.#begin({ withMicrophone: this.usedMicrophone });
    else this.live.end();
  }

  async #micAction() {
    if (this.phase === 'lost') {
      this.resumeId = null;
      show(this.trouble);
      this.#setPhase('idle');
      this.mainButton.focus();
      return;
    }
    const { live } = this;
    const { microphone } = live.state;
    if (microphone !== 'off') {
      live.setMuted(microphone === 'on');
      this.#render();
      return;
    }
    show(this.trouble);
    const opened = live.openMicrophone();
    this.#render();
    try {
      await opened;
      this.usedMicrophone = true;
    } catch (error) {
      if (!live.ended) show(this.trouble, problem(error.message));
    }
    this.#render();
  }

  async #sendTyped() {
    const text = this.input.value.trim();
    if (!text || this.phase === 'connecting') return;
    const connected = this.live && !this.live.ended;
    if (!connected && !(await this.#begin({ withMicrophone: false }))) return;
    this.input.value = '';
    show(this.trouble);
    // Interrupting comes first, so the answer is closed before the new message appears below it.
    this.live.sendText(text);
    this.transcript.addTyped(text);
  }

  /** Connect. Resolves to true once the conversation is open. */
  async #begin({ withMicrophone }) {
    const { agent, resumeId } = this;
    show(this.trouble);
    this.usedMicrophone = withMicrophone;
    this.canInterruptByVoice = agent.runtime_config.barge_in_enabled;
    if (resumeId) {
      this.transcript.newConnection();
    } else {
      this.transcript.clear();
      this.bubbles.clear();
      show(this.log);
    }

    const live = new LiveSession({
      url: liveUrl(),
      getToken: (options) => this.api.accessToken(options),
      createAudio: () => new AudioEngine(),
      handlers: {
        onPhase: (phase) => this.#onLivePhase(live, phase),
        onMessage: (message) => this.#onMessage(message),
        onProblem: (error) => this.#onProblem(error),
      },
    });
    this.live = live;
    try {
      const ready = await live.start({
        agentId: agent.id,
        language: this.languagePicker.value,
        conversationId: resumeId,
        withMicrophone,
        voiceInterrupts: this.canInterruptByVoice,
      });
      if (!ready) return false;
      this.resumeId = null;
      this.#stayAwake();
      return true;
    } catch (error) {
      if (!TEMPORARY.has(error.code) && error.name !== 'MicrophoneError') this.resumeId = null;
      this.#setPhase('idle');
      this.#onStartFailed(error);
      return false;
    }
  }

  // ── What happens during the conversation ─────────────────

  #onLivePhase(live, phase) {
    if (phase === 'lost') this.resumeId = live.conversationId;
    if (phase === 'lost' || phase === 'idle') this.#allowSleep();
    this.#setPhase(phase);
  }

  #onMessage(message) {
    if (message.type === 'no_speech') {
      this.advice = 'I could not make out any words. Please say it again.';
      return;
    }
    this.transcript.apply(message);
  }

  #onProblem(error) {
    this.#render();
    show(this.trouble, problem(error.message));
  }

  #onStartFailed(error) {
    if (error.code === 'SIGNED_OUT') return;
    const typeInstead =
      error.name === 'MicrophoneError' &&
      button('Continue without a microphone', { onClick: () => this.#begin({ withMicrophone: false }) });
    show(this.trouble, problem(error.message, typeInstead));
  }

  /** Keep the newest line in view, also when a keyboard opens, unless the person scrolled up. */
  #followTranscript() {
    const { log } = this;
    let following = true;
    log.addEventListener('scroll', () => {
      following = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
    });
    this.scrollToEnd = () => {
      if (following) log.scrollTop = log.scrollHeight;
    };
    this.resizing = new ResizeObserver(this.scrollToEnd);
    this.resizing.observe(log);
  }

  #showEntry(entry) {
    const existing = this.bubbles.get(entry.id);
    const note = noteFor(entry);
    if (existing) {
      if (existing.body.textContent !== entry.text) existing.body.textContent = entry.text;
      existing.footer.textContent = note;
    } else {
      const bubble = messageBubble({
        role: entry.role,
        name: entry.role === 'customer' ? 'You' : this.agent.name,
        text: entry.text,
        note,
      });
      this.bubbles.set(entry.id, bubble);
      this.log.append(bubble.element);
    }
    this.bubbles.get(entry.id).element.dataset.status = entry.status;
    this.scrollToEnd();
    if (entry.status === 'done' && !entry.announced) {
      entry.announced = true;
      // With the microphone on the answer is heard: a screen reader would talk over the agent.
      const heard = entry.role === 'agent' && this.live.state.microphone === 'on';
      if (!heard) this.#announce(`${entry.role === 'customer' ? 'You' : this.agent.name}: ${entry.text}`);
    }
  }

  /** Tell screen readers. Only finished sentences: streaming words would be read over and over. */
  #announce(text) {
    this.announcer.append(h('p', null, text));
    if (this.announcer.childElementCount > 10) this.announcer.firstElementChild.remove();
  }

  // Phones would otherwise switch off, and with the screen the microphone, during a long answer.
  async #stayAwake() {
    if (this.wakeLock && !this.wakeLock.released) return;
    try {
      this.wakeLock = await navigator.wakeLock?.request('screen');
    } catch {
      // Refused, for example in battery saver mode; the conversation works without it.
    }
    if (this.live.ended) this.#allowSleep();
  }

  #allowSleep() {
    this.wakeLock?.release();
    this.wakeLock = null;
  }
}

function setButton(element, iconName, label) {
  if (element.dataset.label === label) return;
  element.dataset.label = label;
  show(element, icon(iconName), h('span', null, label));
}

function noteFor({ role, status, language, metrics }) {
  if (role === 'customer') return language ? languageName(language) : '';
  if (status === 'streaming') return 'Answering…';
  const times = [
    metrics.first_audio_ms != null && `Answered in ${formatSeconds(metrics.first_audio_ms)}`,
    metrics.stt_ms > 0 && `understood in ${formatSeconds(metrics.stt_ms)}`,
    metrics.total_ms != null && `complete after ${formatSeconds(metrics.total_ms)}`,
  ];
  return [status === 'interrupted' && 'Interrupted', ...times].filter(Boolean).join(' · ');
}
