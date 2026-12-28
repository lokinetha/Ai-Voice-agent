/**
 * Where sign-in tokens live: in this tab only, or on the device when the person ticked
 * "Keep me signed in".
 */

const KEY = 'voiceforge.session';

export class SessionStore {
  constructor(tabStorage = sessionStorage, deviceStorage = localStorage) {
    this.tab = tabStorage;
    this.device = deviceStorage;
  }

  /** @returns {{accessToken: string, refreshToken: string, expiresAt: number}|null} */
  read() {
    const stored = this.tab.getItem(KEY) ?? this.device.getItem(KEY);
    return stored ? JSON.parse(stored) : null;
  }

  /** Save a token response. Without `remember`, stays wherever the session already is. */
  save(response, remember = this.device.getItem(KEY) !== null) {
    this.clear();
    const tokens = {
      accessToken: response.access_token,
      refreshToken: response.refresh_token,
      expiresAt: Date.now() + response.expires_in_seconds * 1000,
    };
    (remember ? this.device : this.tab).setItem(KEY, JSON.stringify(tokens));
  }

  clear() {
    this.tab.removeItem(KEY);
    this.device.removeItem(KEY);
  }
}
