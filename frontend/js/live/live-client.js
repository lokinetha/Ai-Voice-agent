/** Speaks the /voice/live WebSocket protocol; knows nothing about audio devices or the page. */

const READY_TIMEOUT_MS = 30000;
const NORMAL_CLOSURE = 1000;

export class LiveError extends Error {
  constructor(code, message) {
    super(message);
    this.name = 'LiveError';
    this.code = code;
  }
}

export class LiveClient {
  /**
   * @param {string} url
   * @param {object} handlers
   * @param {(message: object) => void} handlers.onMessage every JSON message after "ready"
   * @param {(message: object, wav: ArrayBuffer) => void} handlers.onAudio one spoken sentence
   * @param {(error: LiveError) => void} handlers.onLost the connection ended without being asked to
   * @param {typeof WebSocket} [Socket]
   */
  constructor(url, handlers, Socket = globalThis.WebSocket) {
    this.url = url;
    this.handlers = handlers;
    this.Socket = Socket;
    this.socket = null;
    this.audioHeader = null;
    this.abandon = null;
  }

  /** Open the socket and start a session. Resolves with the "ready" message. */
  connect({ token, agentId, language, conversationId }) {
    return new Promise((resolve, reject) => {
      const socket = new this.Socket(this.url);
      socket.binaryType = 'arraybuffer';
      this.socket = socket;
      let ready = false;

      const timer = setTimeout(() => {
        fail(new LiveError('TIMEOUT', 'The server took too long to answer. Try again in a moment.'));
      }, READY_TIMEOUT_MS);

      this.abandon = () => {
        clearTimeout(timer);
        reject(new LiveError('CANCELLED', 'The call was ended before it was connected.'));
      };
      const fail = (error) => {
        clearTimeout(timer);
        if (this.socket !== socket) return;
        this.socket = null;
        socket.close();
        if (ready) this.handlers.onLost(error);
        else reject(error);
      };

      socket.onopen = () => {
        socket.send(
          JSON.stringify({
            type: 'start',
            token,
            agent_id: agentId,
            language,
            conversation_id: conversationId ?? null,
          }),
        );
      };
      socket.onmessage = ({ data }) => {
        if (this.socket !== socket) return;
        if (typeof data !== 'string') {
          const header = this.audioHeader;
          this.audioHeader = null;
          if (header) this.handlers.onAudio(header, data);
          return;
        }
        const message = JSON.parse(data);
        if (message.type === 'ready') {
          clearTimeout(timer);
          ready = true;
          resolve(message);
        } else if (message.type === 'error' && message.fatal) {
          fail(new LiveError(message.code, message.message));
        } else if (message.type === 'audio') {
          this.audioHeader = message;
        } else {
          this.handlers.onMessage(message);
        }
      };
      socket.onclose = () => {
        fail(
          ready
            ? new LiveError('CONNECTION_LOST', 'The connection to the server was lost.')
            : new LiveError(
                'CONNECTION_FAILED',
                'Could not connect to the server. Check your internet connection and try again.',
              ),
        );
      };
    });
  }

  /** @param {Int16Array} frame 16 kHz mono PCM */
  sendAudio(frame) {
    this.#send(frame);
  }

  endUtterance() {
    this.#sendJson({ type: 'end_of_utterance' });
  }

  sendText(text) {
    this.#sendJson({ type: 'text', text });
  }

  /** Stop the answer. `discard` also drops speech the server has not transcribed yet. */
  interrupt(discard = false) {
    this.#sendJson(discard ? { type: 'interrupt', discard } : { type: 'interrupt' });
  }

  /** End the session on purpose; a connection attempt still under way is rejected. */
  close() {
    const { socket } = this;
    if (!socket) return;
    this.#sendJson({ type: 'stop' });
    this.socket = null;
    socket.close(NORMAL_CLOSURE);
    this.abandon();
  }

  #sendJson(message) {
    this.#send(JSON.stringify(message));
  }

  #send(data) {
    if (this.socket?.readyState === this.Socket.OPEN) this.socket.send(data);
  }
}
