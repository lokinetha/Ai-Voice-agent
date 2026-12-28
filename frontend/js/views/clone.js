import { button, field, h, icon, loading, problem, select, show, whileBusy } from '../dom.js';
import { formatBytes, formatDayTime, humanize, plural, textLanguage } from '../format.js';
import { SPOKEN_LANGUAGES, dropArea, loadInto, pause, section } from './shared.js';

const ACCEPTED = ['wav', 'mp3', 'm4a', 'ogg', 'webm', 'txt'];
const MOST_FILES = 20;
const POLL_MS = 2000;

const STEPS = [
  ['QUEUED', 'Waiting to start'],
  ['TRANSCRIBING', 'Listening to the recordings'],
  ['ANALYZING', 'Working out how the conversations go'],
  ['BUILDING', 'Building the agent'],
  ['COMPLETED', 'Ready to talk'],
];

export function mount(root, context) {
  if (context.detail) mountJob(root, context, context.detail);
  else mountStart(root, context);
}

const jobPath = (id) => `/cloning/jobs/${encodeURIComponent(id)}`;

// ── Start a job, see earlier ones ──────────────────────────

function mountStart(root, { api, workspace, signal, navigate }) {
  const jobs = h('div', null, loading('Loading earlier clones…'));
  show(
    root,
    h(
      'header',
      { class: 'page-head' },
      h('h1', null, 'Clone an agent'),
      h(
        'p',
        null,
        'Upload recordings or transcripts of your best calls. VoiceForge learns the greeting, the steps, ' +
          'the answers to objections and the tone, and builds an agent that follows them.',
      ),
    ),
    h(
      'div',
      { class: 'columns' },
      section('clone-new', 'New clone', {}, startForm()),
      section('clone-jobs', 'Earlier clones', { panel: true }, jobs),
    ),
  );
  loadInto(jobs, signal, async () => {
    const list = await api.get(`/cloning/jobs?workspace_id=${encodeURIComponent(workspace.id)}`);
    show(
      jobs,
      list.length === 0
        ? h('p', { class: 'empty' }, 'None yet.')
        : h('ul', { class: 'rows' }, list.map(jobRow)),
    );
  });

  function startForm() {
    const name = h('input', { type: 'text', required: true, maxlength: '100', autocomplete: 'off' });
    const language = select(SPOKEN_LANGUAGES, 'auto');
    const input = h('input', {
      type: 'file',
      multiple: true,
      accept: ACCEPTED.map((extension) => `.${extension}`).join(','),
      class: 'drop__input',
      onChange: () => {
        addFiles([...input.files]);
        input.value = '';
      },
    });
    const chosen = h('ul', { class: 'rows' });
    const progress = h('div');
    const outcome = h('div');
    const submit = h('button', { type: 'submit', class: 'button button--primary' }, 'Build agent');
    let files = [];

    function addFiles(added) {
      show(outcome);
      const usable = added.filter((file) => ACCEPTED.includes(file.name.split('.').pop().toLowerCase()));
      const isNew = (file) => !files.some(({ name: n, size }) => n === file.name && size === file.size);
      files = [...files, ...usable.filter(isNew)];
      if (usable.length < added.length) {
        show(outcome, problem(`Some files were left out. Use ${ACCEPTED.join(', ')}.`));
      }
      if (files.length > MOST_FILES) {
        files = files.slice(0, MOST_FILES);
        show(outcome, problem(`You can use up to ${MOST_FILES} files. The first ${MOST_FILES} were kept.`));
      }
      showFiles();
    }

    function showFiles() {
      show(
        chosen,
        files.map((file) =>
          h(
            'li',
            { class: 'row-item' },
            h(
              'div',
              { class: 'row-item__main' },
              h('h3', null, file.name),
              h('p', { class: 'meta' }, formatBytes(file.size)),
            ),
            button('Remove', {
              look: 'quiet',
              'aria-label': `Remove ${file.name}`,
              onClick: () => {
                files = files.filter((other) => other !== file);
                showFiles();
              },
            }),
          ),
        ),
      );
    }

    async function send() {
      const form = new FormData();
      form.append('workspace_id', workspace.id);
      form.append('agent_name', name.value.trim());
      form.append('language', language.value);
      for (const file of files) form.append('files', file);
      const bar = h('progress', { max: '1', value: '0', 'aria-label': 'Upload' });
      show(progress, bar, h('p', { class: 'meta' }, 'Uploading. Keep this page open until it is done.'));
      try {
        const job = await api.upload('/cloning/jobs', form, (share) => {
          bar.value = share;
        });
        if (!signal.aborted) navigate(`#/clone/${encodeURIComponent(job.id)}`);
      } catch (error) {
        show(outcome, problem(error.message));
      } finally {
        show(progress);
      }
    }

    return h(
      'form',
      {
        class: 'stack',
        onSubmit: (event) => {
          event.preventDefault();
          if (files.length === 0) {
            show(outcome, problem('Choose at least one recording or transcript.'));
            return;
          }
          show(outcome);
          whileBusy(submit, send);
        },
      },
      field('Agent name', name),
      field('Language of the recordings', language),
      dropArea(
        input,
        'Recordings and transcripts',
        `Up to ${MOST_FILES} files: ${ACCEPTED.join(', ')}. Only use recordings you are allowed to use.`,
        addFiles,
      ),
      chosen,
      progress,
      outcome,
      submit,
    );
  }
}

const TONE = { COMPLETED: 'good', FAILED: 'bad' };
const stepLabel = (status) =>
  status === 'FAILED' ? 'Did not work' : (STEPS.find(([code]) => code === status)?.[1] ?? humanize(status));

const jobRow = (job) =>
  h(
    'li',
    { class: 'row-item' },
    h(
      'div',
      { class: 'row-item__main' },
      h('h3', null, h('a', { href: `#/clone/${encodeURIComponent(job.id)}` }, job.agent_name)),
      h(
        'p',
        { class: 'meta' },
        h('span', { class: `status status--${TONE[job.status] ?? 'waiting'}` }, stepLabel(job.status)),
        h('span', null, formatDayTime(job.created_at)),
      ),
    ),
  );

// ── One job ────────────────────────────────────────────────

function mountJob(root, { api, signal }, jobId) {
  const title = h('h1', null, 'Clone');
  const state = h('div', null, loading('Loading…'));
  const result = h('div');
  show(
    root,
    h('header', { class: 'page-head' }, h('a', { class: 'back', href: '#/clone' }, icon('back'), 'All clones'), title),
    state,
    result,
  );
  loadInto(state, signal, follow);

  async function follow() {
    let shown = null;
    let steps = null;
    for (;;) {
      const job = await api.get(jobPath(jobId));
      title.textContent = job.agent_name;
      const finished = job.status === 'COMPLETED' || job.status === 'FAILED';
      if (finished) {
        showResult(job);
        return;
      }
      if (job.status !== shown) {
        steps = progressSteps(job);
        show(state, steps.element);
        shown = job.status;
      }
      steps.bar.value = job.progress;
      await pause(POLL_MS, signal);
    }
  }

  function showResult(job) {
    if (job.status === 'FAILED') {
      show(
        state,
        problem(
          job.error_message || 'The agent could not be built from these files.',
          h('a', { class: 'button', href: '#/clone' }, 'Try with other files'),
        ),
      );
      return;
    }
    show(
      state,
      h(
        'div',
        { class: 'done' },
        h('p', { class: 'done__title', role: 'status' }, `${job.agent_name} is ready to talk`),
        h('p', null, `Learned from ${plural(job.sources.length, 'file')}.`),
        h(
          'a',
          { class: 'button button--primary', href: `#/talk?agent=${encodeURIComponent(job.agent_id)}` },
          icon('mic'),
          `Talk to ${job.agent_name}`,
        ),
      ),
    );
    if (job.blueprint) show(result, blueprintView(job.blueprint));
  }
}

function progressSteps(job) {
  const current = STEPS.findIndex(([code]) => code === job.status);
  const bar = h('progress', { max: '100', value: String(job.progress), 'aria-label': 'Progress' });
  const element = h(
    'div',
    { class: 'panel stack' },
    h('p', { role: 'status', class: 'done__title' }, stepLabel(job.status)),
    bar,
    h(
      'ol',
      { class: 'steps' },
      STEPS.map(([, label], index) =>
        h(
          'li',
          {
            class: index < current ? 'steps__done' : null,
            'aria-current': index === current ? 'step' : null,
          },
          label,
        ),
      ),
    ),
    h('p', { class: 'hint' }, 'You can leave this page. The work goes on, and you find it again under Clone.'),
  );
  return { element, bar };
}

// ── What was learned ───────────────────────────────────────

function blueprintView(blueprint) {
  const { goals = [], stages = [], rules = [], objections = [], examples = [] } = blueprint;
  const name = blueprint.persona_name || 'Agent';
  const { industry, tone, formality, pacing } = blueprint;
  return h(
    'section',
    { class: 'blueprint', 'aria-labelledby': 'blueprint-title' },
    h('h2', { id: 'blueprint-title' }, 'What it learned'),
    h(
      'div',
      { class: 'blueprint__persona' },
      h('h3', null, [name, blueprint.persona_role].filter(Boolean).join(', ')),
      blueprint.persona_description && text(blueprint.persona_description),
      blueprint.description && text(blueprint.description),
      h(
        'p',
        { class: 'meta' },
        [industry, humanize(tone), humanize(formality), `${humanize(pacing)} pace`]
          .filter(Boolean)
          .map((item) => h('span', null, item)),
      ),
    ),
    part('Goals', 'ul', goals, (goal) => [strong(goal.name), text(goal.description)]),
    part('Steps of the conversation', 'ol', stages, (stage) => [strong(stage.name), text(stage.description)]),
    part('Rules', 'ul', rules, (rule) => [
      strong(rule.name),
      text([rule.condition && `When: ${rule.condition}`, rule.action].filter(Boolean).join('. ')),
    ]),
    part('Answers to objections', 'ul', objections, (objection) => [
      strong(`“${objection.trigger_phrase}”`),
      text(objection.response_strategy),
      objection.recommended_response && text(`“${objection.recommended_response}”`),
    ]),
    part('Examples', 'ul', examples, (example) => [
      strong(example.scenario),
      text(`Customer: ${example.user_input}`),
      text(`${name}: ${example.ideal_response}`),
    ]),
  );
}

const strong = (value) => h('p', { class: 'blueprint__item', lang: textLanguage(value) }, value);
const text = (value) => value && h('p', { lang: textLanguage(value) }, value);

function part(title, listTag, items, render) {
  if (items.length === 0) return null;
  return h('section', null, h('h3', null, title), h(listTag, null, items.map((item) => h('li', null, render(item)))));
}
