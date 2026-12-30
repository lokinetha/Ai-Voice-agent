import { button, field, h, loading, problem, show, whileBusy } from '../dom.js';

const PASSWORD_LENGTH = 10;

/** Sign in, or set up the first account when the server has none. */
export async function mount(root, { api, onSignedIn, message }) {
  show(root, loading('Loading…'));
  let signupOpen = false;
  let unavailable = null;
  try {
    signupOpen = (await api.signupStatus()).signup_open;
  } catch (error) {
    unavailable = error.message;
  }
  // Someone who was signed in before has an account: do not greet them with the sign-up form.
  showForm(signupOpen && !message);

  function showForm(isSignup) {
    const form = isSignup ? signupForm() : signinForm();
    const other = isSignup ? 'I already have an account' : 'Create an account';
    show(
      root,
      h(
        'main',
        { class: 'auth' },
        h(
          'div',
          { class: 'auth__sign' },
          h('img', { src: '/favicon.svg', alt: '', width: '56', height: '56' }),
          h('p', { class: 'auth__name' }, 'VoiceForge'),
          h('p', null, 'Voice agents that answer your customers in English and Telugu.'),
        ),
        h(
          'div',
          { class: 'auth__form' },
          h('h1', null, isSignup ? 'Set up your account' : 'Sign in'),
          (message || unavailable) && problem(message ?? unavailable),
          form,
          signupOpen
            ? button(other, { look: 'quiet', onClick: () => showForm(!isSignup) })
            : h('p', { class: 'hint' }, 'No account? Ask an administrator of your organization to add you.'),
        ),
      ),
    );
    form.querySelector('input').focus();
  }

  function signinForm() {
    const email = emailInput();
    const password = h('input', { type: 'password', autocomplete: 'current-password', required: true });
    return credentialsForm({
      fields: [field('Email', email), field('Password', password)],
      action: 'Sign in',
      send: (remember) => api.signIn({ email: email.value.trim(), password: password.value }, remember),
    });
  }

  function signupForm() {
    const organization = h('input', { type: 'text', autocomplete: 'organization', required: true, maxlength: '100' });
    const email = emailInput();
    const password = h('input', {
      type: 'password',
      autocomplete: 'new-password',
      required: true,
      minlength: String(PASSWORD_LENGTH),
      maxlength: '128',
    });
    return credentialsForm({
      fields: [
        field('Business name', organization),
        field('Email', email),
        field('Password', password, `At least ${PASSWORD_LENGTH} characters. A few random words work well.`),
      ],
      action: 'Create account',
      send: (remember) =>
        api.signUp(
          { organization_name: organization.value.trim(), email: email.value.trim(), password: password.value },
          remember,
        ),
    });
  }

  function credentialsForm({ fields, action, send }) {
    const remember = h('input', { type: 'checkbox', id: 'remember' });
    const outcome = h('div');
    const submit = h('button', { type: 'submit', class: 'button button--primary button--wide' }, action);
    return h(
      'form',
      {
        class: 'stack',
        onSubmit: (event) => {
          event.preventDefault();
          show(outcome);
          whileBusy(submit, async () => {
            try {
              await send(remember.checked);
            } catch (error) {
              show(outcome, problem(error.message));
              return;
            }
            onSignedIn();
          });
        },
      },
      fields,
      h('label', { class: 'check', for: 'remember' }, remember, 'Keep me signed in on this device'),
      outcome,
      submit,
    );
  }
}

const emailInput = () => h('input', { type: 'email', autocomplete: 'username', required: true, inputmode: 'email' });
