import { button, h, icon, loading, show, whileBusy } from '../dom.js';
import { formatDayTime, formatTime, humanize, languageName, plural } from '../format.js';
import { loadInto, messageBubble, section } from './shared.js';

const PAGE = 50;
const MESSAGE_PAGE = 200;

export function mount(root, context) {
  if (context.detail) mountConversation(root, context, context.detail);
  else mountList(root, context);
}

/** Names of all agents, archived ones included, by id. */
async function agentNames({ api, workspace }) {
  const agents = await api.get(`/agents/workspace/${encodeURIComponent(workspace.id)}`);
  return new Map(agents.map(({ id, name }) => [id, name]));
}

const agentName = (names, id) => names.get(id) ?? 'Removed agent';

// ── All conversations ──────────────────────────────────────

function mountList(root, context) {
  const { api, workspace, signal } = context;
  const list = h('ul', { class: 'rows' });
  const more = h('div', null, loading('Loading conversations…'));
  let names;
  let shown = 0;

  show(
    root,
    h(
      'header',
      { class: 'page-head' },
      h('h1', null, 'History'),
      h('p', null, 'Every conversation your agents have had, newest first.'),
    ),
    list,
    more,
  );
  loadInto(more, signal, async () => {
    names = await agentNames(context);
    await nextPage();
  });

  async function nextPage() {
    const page = await api.get(
      `/conversations?workspace_id=${encodeURIComponent(workspace.id)}&limit=${PAGE}&offset=${shown}`,
    );
    shown += page.length;
    list.append(...page.map(conversationRow));
    if (shown === 0) {
      show(
        more,
        h(
          'div',
          { class: 'empty' },
          h('p', null, 'No conversations yet. Talk to one of your agents and it appears here.'),
          h('a', { class: 'button', href: '#/talk' }, icon('talk'), 'Go to Talk'),
        ),
      );
    } else if (page.length === PAGE) {
      const next = button('Show older conversations', {
        onClick: () => whileBusy(next, () => loadInto(more, signal, nextPage)),
      });
      show(more, next);
    } else {
      show(more);
    }
  }

  const conversationRow = (conversation) =>
    h(
      'li',
      { class: 'row-item' },
      h(
        'div',
        { class: 'row-item__main' },
        h(
          'h3',
          null,
          h('a', { href: `#/history/${encodeURIComponent(conversation.id)}` }, agentName(names, conversation.agent_id)),
        ),
        h(
          'p',
          { class: 'meta' },
          h('span', null, formatDayTime(conversation.created_at)),
          h('span', null, plural(conversation.message_count, 'message')),
          h('span', null, languageName(conversation.language)),
        ),
      ),
    );
}

// ── One conversation ───────────────────────────────────────

function mountConversation(root, context, conversationId) {
  const { api, signal } = context;
  const title = h('h1', null, 'Conversation');
  const facts = h('p', { class: 'meta' });
  const summary = h('div');
  const messages = h('ol', { class: 'log log--page' });
  const state = h('div', null, loading('Loading messages…'));
  show(
    root,
    h(
      'header',
      { class: 'page-head' },
      h('a', { class: 'back', href: '#/history' }, icon('back'), 'All conversations'),
      title,
      facts,
    ),
    summary,
    messages,
    state,
  );

  loadInto(state, signal, async () => {
    const path = `/conversations/${encodeURIComponent(conversationId)}`;
    const [conversation, names] = await Promise.all([api.get(path), agentNames(context)]);
    const agent = agentName(names, conversation.agent_id);
    title.textContent = `Conversation with ${agent}`;
    show(
      facts,
      h('span', null, formatDayTime(conversation.created_at)),
      h('span', null, plural(conversation.message_count, 'message')),
      h('span', null, languageName(conversation.language)),
    );
    if (conversation.summary) {
      const text = h('p', null, conversation.summary.text);
      show(summary, section('summary', 'Summary', { panel: true }, text));
    }
    await loadMessages(path, agent);
  });

  async function loadMessages(path, agent) {
    show(messages);
    let page;
    let after = '';
    do {
      page = await api.get(`${path}/messages?limit=${MESSAGE_PAGE}${after}`);
      messages.append(...page.map((message) => messageRow(message, agent)));
      after = `&after_sequence=${page.at(-1)?.sequence_number}`;
    } while (page.length === MESSAGE_PAGE);
    const silent = messages.childElementCount === 0;
    show(state, silent && h('p', { class: 'empty' }, 'Nothing was said in this conversation.'));
  }
}

function messageRow(message, agent) {
  const fromCustomer = message.participant_role === 'CUSTOMER';
  return messageBubble({
    role: fromCustomer ? 'customer' : 'agent',
    name: fromCustomer ? 'Customer' : message.participant_role === 'AGENT' ? agent : humanize(message.participant_role),
    text: message.content,
    note: formatTime(message.created_at),
  }).element;
}
