/**
 * The one word that describes the conversation right now.
 *
 * @param {object} state
 * @param {'idle'|'connecting'|'open'|'lost'} state.connection
 * @param {'off'|'on'|'muted'} state.microphone
 * @param {boolean} state.userSpeaking the person is talking
 * @param {boolean} state.awaitingReply something was said and no answer has started
 * @param {boolean} state.replying the agent's answer has started and is not finished
 * @param {boolean} state.playing the agent can be heard
 * @returns {'idle'|'connecting'|'lost'|'hearing'|'speaking'|'thinking'|'listening'|'muted'|'typing'}
 */
export function phaseOf(state) {
  if (state.connection !== 'open') return state.connection;
  if (state.userSpeaking) return 'hearing';
  if (state.playing || state.replying) return 'speaking';
  if (state.awaitingReply) return 'thinking';
  return { on: 'listening', muted: 'muted', off: 'typing' }[state.microphone];
}
