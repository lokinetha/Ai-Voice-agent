import { button, confirmAction, field, h, icon, loading, problem, show, whileBusy } from '../dom.js';
import { formatBytes, plural, textLanguage } from '../format.js';
import { dropArea, loadInto, pause, section } from './shared.js';

const ACCEPTED = '.pdf,.docx,.txt,.md,.png,.jpg,.jpeg';
const POLL_MS = 3000;
const STATUS = {
  INDEXED: ['good', 'Ready to use'],
  PENDING: ['waiting', 'Waiting'],
  PROCESSING: ['waiting', 'Reading'],
  FAILED: ['bad', 'Could not be read'],
  ARCHIVED: ['waiting', 'Archived'],
};

export function mount(root, context) {
  if (context.detail) mountBase(root, context, context.detail);
  else mountList(root, context);
}

// ── All knowledge bases ────────────────────────────────────

function mountList(root, { api, workspace, signal, navigate }) {
  const list = h('div', null, loading('Loading knowledge bases…'));
  show(
    root,
    h(
      'header',
      { class: 'page-head' },
      h('h1', null, 'Knowledge'),
      h(
        'p',
        null,
        'Upload price lists, policies and manuals. ' +
          'Every agent in this workspace looks things up here while it talks.',
      ),
    ),
    h(
      'div',
      { class: 'columns' },
      section('bases', 'Knowledge bases', {}, list),
      section('bases-new', 'Create a knowledge base', { panel: true }, createForm()),
    ),
  );

  loadInto(list, signal, async () => {
    const bases = await api.get(`/knowledge-bases/workspace/${encodeURIComponent(workspace.id)}`);
    if (bases.length === 0) {
      show(list, h('p', { class: 'empty' }, 'Nothing here yet. Create a knowledge base, then upload documents to it.'));
      return;
    }
    show(
      list,
      h(
        'ul',
        { class: 'rows' },
        bases.map((base) =>
          h(
            'li',
            { class: 'row-item' },
            h(
              'div',
              { class: 'row-item__main' },
              h('h3', null, h('a', { href: `#/knowledge/${encodeURIComponent(base.id)}` }, base.name)),
              base.description && h('p', null, base.description),
              h('p', { class: 'meta' }, h('span', null, plural(base.document_count, 'document'))),
            ),
          ),
        ),
      ),
    );
  });

  function createForm() {
    const name = h('input', { type: 'text', required: true, maxlength: '100', autocomplete: 'off' });
    const description = h('input', { type: 'text', maxlength: '500', autocomplete: 'off' });
    const outcome = h('div');
    const submit = h('button', { type: 'submit', class: 'button button--primary' }, 'Create knowledge base');
    return h(
      'form',
      {
        class: 'stack',
        onSubmit: (event) => {
          event.preventDefault();
          show(outcome);
          whileBusy(submit, async () => {
            try {
              const base = await api.post('/knowledge-bases', {
                workspace_id: workspace.id,
                name: name.value.trim(),
                description: description.value.trim(),
              });
              if (!signal.aborted) navigate(`#/knowledge/${encodeURIComponent(base.id)}`);
            } catch (error) {
              show(outcome, problem(error.message));
            }
          });
        },
      },
      field('Name', name, 'For example: Prices and offers'),
      field('What is in it (optional)', description),
      outcome,
      submit,
    );
  }
}

// ── One knowledge base ─────────────────────────────────────

function mountBase(root, { api, signal, signedOut, toast }, baseId) {
  const basePath = `/knowledge-bases/${encodeURIComponent(baseId)}`;
  const title = h('h1', null, 'Knowledge base');
  const description = h('p');
  const documents = h('div', null, loading('Loading documents…'));
  const uploads = h('ul', { class: 'rows' });

  show(
    root,
    h(
      'header',
      { class: 'page-head' },
      h('a', { class: 'back', href: '#/knowledge' }, icon('back'), 'All knowledge bases'),
      title,
      description,
    ),
    h(
      'div',
      { class: 'columns' },
      section('documents', 'Documents', {}, uploadArea(), uploads, documents),
      section('try', 'Try a question', { panel: true }, questionForm()),
    ),
  );
  loadInto(documents, signal, async () => {
    const base = await api.get(basePath);
    title.textContent = base.name;
    description.textContent = base.description;
    await refresh();
  });

  let polling = false;

  async function refresh() {
    const list = await api.get(`${basePath}/documents`);
    showDocuments(list);
    const unfinished = ({ status }) => status === 'PENDING' || status === 'PROCESSING';
    if (list.some(unfinished) && !polling) {
      polling = true;
      pause(POLL_MS, signal)
        .then(() => {
          polling = false;
          return refresh();
        })
        .catch((error) => {
          polling = false;
          if (!signal.aborted) show(documents, problem(error.message));
        });
    }
  }

  function showDocuments(list) {
    if (list.length === 0) {
      show(documents, h('p', { class: 'empty' }, 'No documents yet. Upload the first one above.'));
      return;
    }
    show(documents, h('ul', { class: 'rows' }, list.map(documentRow)));
  }

  function documentRow(doc) {
    const [tone, label] = STATUS[doc.status] ?? ['waiting', doc.status];
    const remove = button('Delete', {
      look: 'quiet',
      iconName: 'remove',
      'aria-label': `Delete ${doc.file_name}`,
      onClick: () => removeDocument(doc, remove),
    });
    return h(
      'li',
      { class: 'row-item' },
      h(
        'div',
        { class: 'row-item__main' },
        h('h3', null, doc.file_name),
        h(
          'p',
          { class: 'meta' },
          h('span', { class: `status status--${tone}` }, label),
          h('span', null, formatBytes(doc.metadata.size_bytes)),
        ),
        doc.error_message && h('p', { class: 'reason' }, doc.error_message),
      ),
      remove,
    );
  }

  async function removeDocument(doc, control) {
    const confirmed = await confirmAction({
      title: `Delete ${doc.file_name}?`,
      text: 'Agents can no longer use what is in it. This cannot be undone.',
      action: 'Delete document',
    });
    if (!confirmed) return;
    await whileBusy(control, async () => {
      try {
        await api.delete(`${basePath}/documents/${encodeURIComponent(doc.id)}`);
        toast(`${doc.file_name} is deleted`);
        await refresh();
      } catch (error) {
        documents.prepend(problem(error.message));
      }
    });
  }

  function uploadArea() {
    const input = h('input', {
      type: 'file',
      multiple: true,
      accept: ACCEPTED,
      class: 'drop__input',
      onChange: () => {
        uploadAll([...input.files]);
        input.value = '';
      },
    });
    const hint = 'PDF, Word, text, Markdown, PNG or JPEG. Scanned pages work too.';
    return dropArea(input, 'Upload documents', hint, uploadAll);
  }

  // One after the other: reading a document is heavy work for the server. The queue goes on
  // when the person opens another page, but not for whoever signs in next.
  let queue = Promise.resolve();
  function uploadAll(files) {
    for (const file of files) {
      const row = uploadRow(file);
      uploads.append(row.element);
      queue = queue.then(() => uploadOne(file, row));
    }
  }

  async function uploadOne(file, row) {
    if (signedOut.aborted) return;
    const form = new FormData();
    form.append('file', file);
    try {
      await api.upload(`${basePath}/documents/upload`, form, row.progress);
    } catch (error) {
      row.failed(error.message);
      if (signal.aborted && !signedOut.aborted) {
        toast(`${file.name} was not uploaded. ${error.message}`, 'alert');
      }
      return;
    }
    row.element.remove();
    if (!signal.aborted) await loadInto(documents, signal, refresh);
  }

  function questionForm() {
    const question = h('input', { type: 'text', required: true, maxlength: '1000', autocomplete: 'off' });
    const answers = h('div', { 'aria-live': 'polite' });
    const submit = h('button', { type: 'submit', class: 'button button--primary' }, 'Search documents');
    return h(
      'form',
      {
        class: 'stack',
        onSubmit: (event) => {
          event.preventDefault();
          show(answers, loading('Searching…'));
          whileBusy(submit, async () => {
            try {
              const hits = await api.post(`${basePath}/query`, { query: question.value.trim() });
              show(answers, hits.length > 0 ? h('ol', { class: 'passages' }, hits.map(passage)) : noMatch());
            } catch (error) {
              show(answers, problem(error.message));
            }
          });
        },
      },
      field('Question', question, 'Ask what a customer would ask. You see the passages an agent would get.'),
      submit,
      answers,
    );
  }
}

const noMatch = () =>
  h('p', { class: 'empty' }, 'No passage matches. Try other words, or upload a document that covers this.');

const passage = ({ text, score, file_name: fileName }) =>
  h(
    'li',
    null,
    h('p', { class: 'meta' }, h('span', null, fileName), h('span', null, `${Math.round(score * 100)}% match`)),
    h('p', { lang: textLanguage(text) }, text),
  );

function uploadRow(file) {
  const bar = h('progress', { max: '1', value: '0', 'aria-label': `Upload of ${file.name}` });
  const state = h('p', { class: 'meta' }, 'Waiting to upload. Keep VoiceForge open until it is done.');
  const element = h(
    'li',
    { class: 'row-item' },
    h('div', { class: 'row-item__main' }, h('h3', null, file.name), bar, state),
  );
  return {
    element,
    progress(share) {
      bar.value = share;
      state.textContent = `Uploading, ${Math.round(share * 100)}%`;
      if (share < 1) return;
      state.textContent = 'Uploaded. The server is reading it, which can take a minute.';
      bar.removeAttribute('value');
    },
    failed(message) {
      bar.remove();
      show(state, problem(message));
      element.append(button('Dismiss', { look: 'quiet', onClick: () => element.remove() }));
    },
  };
}
