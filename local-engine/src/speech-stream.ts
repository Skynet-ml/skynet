/** One take that T3 turns into words while the user talks. T3 opens it for its own models only. */
import type { T3Connection } from "./connection.ts";
import { askEngine } from "./engine-http.ts";
import { SPEECH_STREAM_MAX_CHUNK_BYTES, SPEECH_STREAM_PATH } from "./t3.ts";
import { LocalChatError } from "./types.ts";

/** A first load of a model can take this long. A page that left sends no more parts, so the take ends too. */
const QUIET_MS = 120_000;

interface Words {
  readonly committed: string;
  readonly tentative: string;
}
type T3Event = { type: "ready" } | { type: "update"; text: Words | null } | { type: "finished"; text: string } | { type: "error" };

const failed = () => new LocalChatError("refused", "The live dictation stopped.", { reason: "stream_ended" });

export class SpeechStream {
  readonly closed: Promise<void>;
  readonly #socket: WebSocket;
  /** T3 answers each part in its order. */
  readonly #waiting: Array<{ resolve(event: T3Event): void; reject(error: LocalChatError): void }> = [];
  #words: Words = { committed: "", tentative: "" };
  #timer: NodeJS.Timeout | undefined;

  private constructor(socket: WebSocket) {
    this.#socket = socket;
    this.closed = new Promise((resolve) => {
      socket.addEventListener("close", () => {
        clearTimeout(this.#timer);
        for (const { reject } of this.#waiting.splice(0)) reject(failed());
        resolve();
      });
    });
    // The close comes after it. Its text can hold the address with the ticket.
    socket.addEventListener("error", () => socket.close());
    socket.addEventListener("message", ({ data }) => {
      let event: T3Event;
      try {
        event = JSON.parse(String(data)) as T3Event;
      } catch {
        return socket.close();
      }
      if (event.type === "error") return socket.close();
      this.#waiting.shift()?.resolve(event);
    });
  }

  static async open(connection: Pick<T3Connection, "http">, options: object): Promise<SpeechStream> {
    const { ticket } = await askEngine<{ ticket: string }>(connection, "/api/auth/websocket-ticket/media", { json: {} });
    const url = new URL(SPEECH_STREAM_PATH, connection.http.baseUrl.replace(/^http/, "ws"));
    url.searchParams.set("wsTicket", ticket);
    const stream = new SpeechStream(new WebSocket(url));
    const ready = stream.#next();
    stream.#socket.addEventListener("open", () => stream.#socket.send(JSON.stringify({ type: "start", options, audioEncoding: "pcm16" })));
    await ready;
    return stream;
  }

  #next(): Promise<T3Event> {
    clearTimeout(this.#timer);
    if (this.#socket.readyState > WebSocket.OPEN) return Promise.reject(failed());
    this.#timer = setTimeout(() => this.#socket.close(), QUIET_MS).unref();
    return new Promise((resolve, reject) => this.#waiting.push({ resolve, reject }));
  }

  async send(data: Uint8Array): Promise<Words> {
    const parts: Array<Promise<T3Event>> = [];
    for (let from = 0; from < data.byteLength; from += SPEECH_STREAM_MAX_CHUNK_BYTES) {
      parts.push(this.#next());
      this.#socket.send(data.slice(from, from + SPEECH_STREAM_MAX_CHUNK_BYTES));
    }
    for (const event of await Promise.all(parts)) if (event.type === "update" && event.text) this.#words = event.text;
    return this.#words;
  }

  async finish(): Promise<{ text: string }> {
    const last = this.#next();
    this.#socket.send(JSON.stringify({ type: "finish" }));
    const event = await last;
    this.#socket.close();
    if (event.type !== "finished") throw failed();
    return { text: event.text };
  }

  stop(): void {
    this.#socket.close();
  }
}
