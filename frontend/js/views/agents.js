import { button, confirmAction, field, h, icon, loading, problem, select, show, whileBusy } from '../dom.js';
import { formatDay, humanize, languageName } from '../format.js';
import { AGENT_LANGUAGES, listAgents, loadInto, section } from './shared.js';

const EXAMPLE = [
  'Example: You answer calls for Lakshmi Sarees in Vijayawada.',
  'We are open 10 am to 9 pm, closed on Tuesdays.',
  'Help callers with prices, delivery and exchanges.',
  "If you don't know something, take their name and number and say we will call back.",
].join(' ');

export function mount(root, context) {
  const { api, workspace, signal, toast } = context;
  const list = h('div', null, loading('Loading agents…'));

  show(
    root,
    h(
      'header',
      { class: 'page-head' },
      h('h1', null, 'Agents'),
      h('p', null, 'Each agent has its own name, language and instructions.'),
    ),
    h(
      'div',
      { class: 'columns' },
      section('agents-list', 'Your agents', {}, list),
      section('agents-new', 'Create an agent', { panel: true }, createForm()),
    ),
  );
  loadInto(list, signal, refresh);

  async function refresh() {
    const agents = await listAgents(context);
    if (agents.length === 0) {
      show(
        list,
        h(
          'div',
          { class: 'empty' },
          h('p', null, 'You have no agents yet. Create one with the form, or build one from recordings of real calls.'),
          h('a', { class: 'button', href: '#/clone' }, icon('clone'), 'Clone from recordings'),
        ),
      );
      return;
    }
    show(list, h('ul', { class: 'rows' }, agents.map(agentRow)));
  }

  function agentRow(agent) {
    const ready = agent.status === 'PUBLISHED';
    const [tone, label] = ready ? ['good', 'Ready to talk'] : ['waiting', humanize(agent.status)];
    const archive = button('Archive', {
      look: 'quiet',
      iconName: 'archive',
      'aria-label': `Archive ${agent.name}`,
      onClick: () => archiveAgent(agent, archive),
    });
    return h(
      'li',
      { class: 'row-item' },
      h(
        'div',
        { class: 'row-item__main' },
        h('h3', null, agent.name),
        h(
          'p',
          { class: 'meta' },
          h('span', { class: `status status--${tone}` }, label),
          h('span', null, languageName(agent.voice_config.language)),
          h('span', null, `Created ${formatDay(agent.created_at)}`),
        ),
      ),
      h(
        'div',
        { class: 'row' },
        ready &&
          h(
            'a',
            {
              class: 'button',
              href: `#/talk?agent=${encodeURIComponent(agent.id)}`,
              'aria-label': `Talk to ${agent.name}`,
            },
            icon('mic'),
            'Talk',
          ),
        archive,
      ),
    );
  }

  async function archiveAgent(agent, control) {
    const confirmed = await confirmAction({
      title: `Archive ${agent.name}?`,
      text: 'It stops taking conversations and leaves this list. Its past conversations stay in History.',
      action: 'Archive agent',
    });
    if (!confirmed) return;
    await whileBusy(control, async () => {
      try {
        await api.post(`/agents/${encodeURIComponent(agent.id)}/archive`);
        toast(`${agent.name} is archived`);
        await refresh();
      } catch (error) {
        if (error.code !== 'SIGNED_OUT') list.prepend(problem(error.message));
      }
    });
  }

  function createForm() {
    const name = h('input', { type: 'text', required: true, maxlength: '100', autocomplete: 'off' });
    const language = select(AGENT_LANGUAGES, 'en-IN');
    const instructions = h('textarea', { rows: '9', required: true, maxlength: '20000' });
    const outcome = h('div');
    const submit = h('button', { type: 'submit', class: 'button button--primary' }, 'Create agent');
    const form = h(
      'form',
      {
        class: 'stack',
        onSubmit: (event) => {
          event.preventDefault();
          show(outcome);
          whileBusy(submit, async () => {
            try {
              const agent = await api.post('/agents/quickstart', {
                workspace_id: workspace.id,
                name: name.value.trim(),
                language: language.value,
                instructions: instructions.value.trim(),
              });
              toast(`${agent.name} is ready to talk`);
              form.reset();
              await refresh();
            } catch (error) {
              if (error.code !== 'SIGNED_OUT') show(outcome, problem(error.message));
            }
          });
        },
      },
      field('Name', name, 'The name your customers will hear.'),
      field('Main language', language),
      field('Instructions', instructions, EXAMPLE),
      outcome,
      submit,
    );
    return form;
  }
}
