/**
 * An address on this computer's loopback whose requests the caller of this API answers.
 *
 * In WSL the CLIs cannot reach the loopback of Windows, where Skynet's own tools are. They call this address, and the
 * requests go to Skynet over the channel that it already has to the engine. This file refuses each request without a
 * chat's token before it reads the body. Skynet then checks that the token belongs to the chat of the path.
 *
 * The address stays open from the first `open` to the end of the engine. Another program could take a port that is free
 * for a moment, and the CLIs would send it their tokens.
 *
 * T3 continues a cut turn by itself when it starts, before Skynet can open its channel. So `prepare` takes the address and
 * the tokens before T3 starts, and a request with one of these tokens waits for the channel. Any other is refused at once.
 */
import { createHash, randomUUID, timingSafeEqual } from "node:crypto";
import { once } from "node:events";
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { LocalChatError, type ToolRelayApi, type ToolRelayEvent } from "./types.ts";

const LOOPBACK = "127.0.0.1";
const BODY_LIMIT = 16 * 1024 * 1024;
/** Bytes of the requests that the caller did not take yet. It is below QUEUE_LIMIT of headless.ts, which ends the session. */
const PENDING_LIMIT = 3 * 1024 * 1024;
/** A CLI keeps one request open for each chat, so this is far above the normal use. */
const OPEN_LIMIT = 256;
const HASH = /^[0-9a-f]{64}$/;
/** Skynet opens its channel a moment after T3 is ready. */
const HOLD_MS = 30_000;

interface Early {
  readonly tokens: ReadonlyArray<Buffer>;
  readonly opened: PromiseWithResolvers<void>;
  held: number;
}

interface Attached {
  readonly emit: (event: ToolRelayEvent) => void;
  readonly waiting: Map<string, ServerResponse>;
  /** The bytes of each request that is read now or that the caller did not take yet. */
  readonly pending: Map<string, number>;
  /** Undefined until the caller told which tokens are valid. */
  tokens?: ReadonlyArray<Buffer>;
  over?: true;
}

export interface ToolRelay {
  readonly api: ToolRelayApi;
  /** Takes the wanted port, or a free one, and returns it. */
  prepare(port: number, tokens: ReadonlyArray<string>): Promise<number>;
  close(): void;
}

export function createToolRelay(holdMs = HOLD_MS): ToolRelay {
  let server: Server | undefined;
  let starting: Promise<Server> | undefined;
  let attached: Attached | undefined;
  let early: Early | undefined;
  let closed = false;

  const start = async (port: number): Promise<Server> => {
    const made = createServer((request, response) => {
      response.on("error", () => {});
      answer(made, request, response).catch(() => response.destroy());
    });
    await listen(made, port).catch((error: NodeJS.ErrnoException) => {
      // Another program took the port of the last time. The caller then makes new tokens.
      if (port === 0 || (error.code !== "EADDRINUSE" && error.code !== "EACCES")) throw error;
      return listen(made, 0);
    });
    if (closed) {
      made.close();
      throw new LocalChatError("disconnected", "The engine stops.");
    }
    return (server = made);
  };
  const bind = async (port: number): Promise<number> => {
    starting ??= start(port).catch((error: unknown) => {
      starting = undefined;
      throw error;
    });
    return ((await starting).address() as AddressInfo).port;
  };
  const answer = async (made: Server, request: IncomingMessage, response: ServerResponse): Promise<void> => {
    const check = () => refusal(request, (made.address() as AddressInfo | null)?.port, attached, early);
    let refused = check();
    if (!refused && !attached?.tokens) {
      await held(early!, response, holdMs);
      if (response.destroyed) return;
      refused = attached?.tokens ? check() : 503;
    }
    if (refused) return refuse(request, response, refused);
    await take(request, response, attached!);
  };
  const leave = (session: Attached) => {
    if (attached === session) attached = undefined;
    session.over = true;
    for (const response of session.waiting.values()) response.destroy();
    session.waiting.clear();
  };

  return {
    api: {
      async open({ port = 0 }, onEvent) {
        const bound = await bind(port);
        // A caller that lost its stream comes back before this side knows that the old stream is over.
        if (attached) leave(attached);
        const session: Attached = (attached = { emit: onEvent, waiting: new Map(), pending: new Map() });
        onEvent({ type: "listening", port: bound });
        return {
          async allow(hashes) {
            if (!hashes.every((hash) => typeof hash === "string" && HASH.test(hash))) throw new LocalChatError("invalid", "A token must come as its SHA-256.");
            session.tokens = hashes.map((hash) => Buffer.from(hash, "hex"));
            early?.opened.resolve();
            early = undefined;
          },
          async answer({ id, status, headers, data, end }) {
            session.pending.delete(id);
            const response = session.waiting.get(id);
            // The CLI went away.
            if (!response) return;
            if (status !== undefined) {
              response.writeHead(status, (headers ?? []).flat());
              response.flushHeaders();
            }
            if (data && !response.write(Buffer.from(data, "base64"))) await Promise.race([once(response, "drain"), once(response, "close")]);
            if (end) {
              session.waiting.delete(id);
              response.end();
            }
          },
          detach: () => leave(session),
        };
      },
    },
    async prepare(port, tokens) {
      early = { tokens: tokens.map((token) => createHash("sha256").update(token).digest()), opened: Promise.withResolvers(), held: 0 };
      return bind(port);
    },
    close() {
      closed = true;
      early?.opened.resolve();
      if (attached) leave(attached);
      server?.close();
      server?.closeAllConnections();
    },
  };
}

function listen(server: Server, port: number): Promise<void> {
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, LOOPBACK, () => {
      server.off("error", reject);
      resolve();
    });
  });
}

/** Waits until Skynet took the address, for a limited time, or until the CLI goes away. */
async function held(early: Early, response: ServerResponse, ms: number): Promise<void> {
  const gone = Promise.withResolvers<void>();
  const timer = setTimeout(gone.resolve, ms);
  response.once("close", gone.resolve);
  early.held++;
  await Promise.race([early.opened.promise, gone.promise]);
  early.held--;
  clearTimeout(timer);
  response.off("close", gone.resolve);
}

/** The status for a request that must not be read, or undefined. */
function refusal(request: IncomingMessage, port: number | undefined, session: Attached | undefined, early: Early | undefined): number | undefined {
  // A web page can reach 127.0.0.1, also through its own DNS name. It always shows itself here.
  if (![`${LOOPBACK}:${port}`, `localhost:${port}`].includes(request.headers.host ?? "")) return 403;
  if (request.headers.origin !== undefined) return 403;
  const tokens = session?.tokens ?? early?.tokens;
  if (!tokens) return 503;
  const given = createHash("sha256").update(/^Bearer (.+)$/.exec(request.headers.authorization ?? "")?.[1] ?? "").digest();
  // All are compared, so the time does not tell which one is near.
  if (tokens.filter((token) => timingSafeEqual(token, given)).length === 0) return 401;
  const open = session?.tokens ? session.waiting.size + session.pending.size : early!.held;
  return open >= OPEN_LIMIT ? 503 : undefined;
}

function refuse(request: IncomingMessage, response: ServerResponse, status: number): void {
  response.writeHead(status).end();
  // A close with unread data resets the connection, and the CLI can lose the answer.
  request.resume();
}

async function take(request: IncomingMessage, response: ServerResponse, session: Attached): Promise<void> {
  const id = randomUUID();
  const headers = request.rawHeaders.flatMap((name, place, all) => (place % 2 ? [] : [[name.toLowerCase(), all[place + 1]!] as const]));
  const event = { type: "request", id, method: request.method ?? "", path: request.url ?? "", headers } as const;
  const frame = Buffer.byteLength(JSON.stringify(event));
  /** One request may be larger than the limit when it is alone: the stream takes one line of any size. */
  const fits = (body: number) => {
    session.pending.set(id, frame + Math.ceil(body / 3) * 4);
    const all = [...session.pending.values()].reduce((sum, bytes) => sum + bytes, 0);
    return session.pending.size === 1 || all <= PENDING_LIMIT;
  };
  const parts: Buffer[] = [];
  let size = 0;
  let sent = false;
  try {
    if (!fits(0)) return refuse(request, response, 503);
    // The end of the loop must not close the connection, because the refusal comes after it.
    for await (const part of request.iterator({ destroyOnReturn: false }) as AsyncIterable<Buffer>) {
      size += part.length;
      if (size > BODY_LIMIT) return refuse(request, response, 413);
      if (!fits(size)) return refuse(request, response, 503);
      parts.push(part);
    }
    if (response.destroyed) return;
    // The caller can leave while the body comes.
    if (session.over) return refuse(request, response, 503);
    session.waiting.set(id, response);
    response.once("close", () => {
      if (session.waiting.delete(id)) session.emit({ type: "gone", id });
    });
    session.emit({ ...event, body: Buffer.concat(parts).toString("base64") });
    sent = true;
  } finally {
    // A request that went out counts until the caller takes it, also when its CLI goes away.
    if (!sent) session.pending.delete(id);
  }
}
