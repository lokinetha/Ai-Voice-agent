/** HTTP access to /api/v1: tokens, one silent renewal, uniform errors, upload progress. */

const BASE = '/api/v1';
const RENEW_BEFORE_MS = 60_000;

class ApiError extends Error {
  constructor(status, code, message) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

export class Api {
  /**
   * @param {import('./session.js').SessionStore} session
   * @param {() => void} onSignedOut called when the session can no longer be renewed
   */
  constructor(session, onSignedOut, transport = {}) {
    this.session = session;
    this.onSignedOut = onSignedOut;
    this.fetch = transport.fetch ?? globalThis.fetch.bind(globalThis);
    this.Request = transport.Request ?? globalThis.XMLHttpRequest;
    this.renewal = null;
  }

  get(path) {
    return this.#authorized((token) => this.#fetchJson('GET', path, undefined, token));
  }

  post(path, body = {}) {
    return this.#authorized((token) => this.#fetchJson('POST', path, body, token));
  }

  delete(path) {
    return this.#authorized((token) => this.#fetchJson('DELETE', path, undefined, token));
  }

  /** Send a form with files. `onProgress` receives the share uploaded, from 0 to 1. */
  upload(path, form, onProgress) {
    return this.#authorized((token) => this.#sendForm(path, form, onProgress, token));
  }

  // ── Signing in ───────────────────────────────────────────

  signupStatus() {
    return this.#fetchJson('GET', '/auth/signup-status');
  }

  async signUp(details, remember) {
    this.session.save(await this.#fetchJson('POST', '/auth/signup', details), remember);
  }

  async signIn(credentials, remember) {
    this.session.save(await this.#fetchJson('POST', '/auth/login', credentials), remember);
  }

  /** An access token that is valid for at least another minute. */
  async accessToken({ renew = false } = {}) {
    const tokens = this.session.read();
    if (!tokens) return this.#signedOut();
    if (!renew && tokens.expiresAt - Date.now() > RENEW_BEFORE_MS) return tokens.accessToken;
    // Requests that find the token expired at the same time share one renewal.
    this.renewal ??= this.#renew(tokens.refreshToken).finally(() => {
      this.renewal = null;
    });
    return this.renewal;
  }

  async #renew(refreshToken) {
    try {
      const response = await this.#fetchJson('POST', '/auth/refresh', { refresh_token: refreshToken });
      this.session.save(response);
      return response.access_token;
    } catch (error) {
      if (error.status >= 400 && error.status < 500 && error.status !== 429) return this.#signedOut();
      throw error;
    }
  }

  #signedOut() {
    this.session.clear();
    this.onSignedOut();
    throw new ApiError(401, 'SIGNED_OUT', 'Your session has ended. Sign in again.');
  }

  async #authorized(send) {
    try {
      return await send(await this.accessToken());
    } catch (error) {
      if (error.status !== 401 || error.code === 'SIGNED_OUT') throw error;
    }
    return send(await this.accessToken({ renew: true }));
  }

  // ── Transport ────────────────────────────────────────────

  async #fetchJson(method, path, body, token) {
    const headers = {};
    if (token) headers.Authorization = `Bearer ${token}`;
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    let response;
    let text;
    try {
      response = await this.fetch(BASE + path, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      text = await response.text();
    } catch {
      throw offline();
    }
    return readResponse(response.status, text);
  }

  // fetch() cannot report upload progress; XMLHttpRequest can.
  #sendForm(path, form, onProgress, token) {
    return new Promise((resolve, reject) => {
      const request = new this.Request();
      request.open('POST', BASE + path);
      request.setRequestHeader('Authorization', `Bearer ${token}`);
      request.upload.onprogress = ({ lengthComputable, loaded, total }) => {
        if (lengthComputable) onProgress(loaded / total);
      };
      request.onload = () => {
        try {
          resolve(readResponse(request.status, request.responseText));
        } catch (error) {
          reject(error);
        }
      };
      request.onerror = () => reject(offline());
      request.send(form);
    });
  }
}

const offline = () =>
  new ApiError(0, 'OFFLINE', 'Could not reach the server. Check your connection and try again.');

function readResponse(status, text) {
  let body = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    // A proxy in front of the server may answer with an HTML error page.
  }
  if (status >= 200 && status < 300) return body;
  throw toApiError(status, body?.detail);
}

function toApiError(status, detail) {
  // FastAPI reports invalid input as a list of problems, one per field.
  if (Array.isArray(detail)) {
    const problems = detail.map(({ loc, msg }) => {
      const field = String(loc.at(-1)).replaceAll('_', ' ');
      return `${field.charAt(0).toUpperCase()}${field.slice(1)}: ${msg.replace(/^Value error, /, '')}`;
    });
    return new ApiError(status, 'INVALID_INPUT', `${problems.join('. ')}.`);
  }
  if (detail?.message) return new ApiError(status, detail.code, detail.message);
  if (status === 413) return new ApiError(status, 'PAYLOAD_TOO_LARGE', 'That file is too large. Choose a smaller one.');
  if (status >= 500) {
    return new ApiError(status, 'INTERNAL_ERROR', 'Something went wrong on the server. Try again in a moment.');
  }
  return new ApiError(status, 'ERROR', typeof detail === 'string' ? detail : `The request failed (${status}).`);
}
