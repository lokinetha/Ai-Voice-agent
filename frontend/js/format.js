/** Turning values from the server into words people read. */

const LANGUAGES = { auto: 'Auto-detect', en: 'English', te: 'Telugu', hi: 'Hindi' };

export function languageName(code) {
  return LANGUAGES[(code ?? '').split('-')[0].toLowerCase()] ?? code ?? '';
}

const TELUGU = /[\u0C00-\u0C7F]/;

/** Value for the `lang` attribute, so Telugu gets its own font size and line height. */
export const textLanguage = (text) => (TELUGU.test(text) ? 'te' : 'en');

const dayFormat = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
const dayTimeFormat = new Intl.DateTimeFormat(undefined, {
  day: 'numeric',
  month: 'short',
  hour: 'numeric',
  minute: '2-digit',
});
const timeFormat = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' });

export const formatDay = (iso) => dayFormat.format(new Date(iso));
export const formatDayTime = (iso) => dayTimeFormat.format(new Date(iso));
export const formatTime = (iso) => timeFormat.format(new Date(iso));

export function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export const formatSeconds = (ms) => `${(ms / 1000).toFixed(1)} s`;

export const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`;

/** "SEMI_FORMAL" → "Semi formal" */
export function humanize(code) {
  const words = String(code).replaceAll('_', ' ').toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}
