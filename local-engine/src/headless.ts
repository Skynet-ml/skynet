/**
 * Serves one LocalChat to Skynet's local backend: an authenticated HTTP API on 127.0.0.1.
 *
 * - `POST /v1/<group>/<method>`: JSON array of arguments in, `{"result"}` or `{"error"}` out.
 * - `GET /v1/stream/<chatId>`: one ChatUpdate per line.
 *   `POST /v1/stream/loadEarlier` with `[chatId]` adds older turns to the open streams of that chat, as a new snapshot line.
 * - `GET /v1/watch/threads|providers|devices|phoneAccess|homeWidgets|connection`, `GET /v1/watch/worktrees|suggestions|handoff/<chatId>`: `{"type":"value","value"}` lines.
 * - `POST /v1/providers/signIn`, `POST /v1/terminal/open`, `POST /v1/devices/openScreen`: a `{"type":"session","id"}` line, then `value` lines.
 *   `POST /v1/session/<id>/<method>` calls the session. A closed request cancels the sign-in or detaches the terminal.
 *
 * Every line stream also has `{"type":"heartbeat"}` lines. An `error` line is the last line.
 */
import { createHash, randomUUID, timingSafeEqual } from "node:crypto";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { LocalChatError, type DeviceScreenEvent, type DeviceScreenSession, type GitRunEvent, type GitRunSession, type LocalChat, type LocalChatErrorCode, type OpenChat, type SignInSession, type SignInStep, type TerminalSession, type Unsubscribe } from "./types.ts";

export interface HeadlessOptions {
  readonly chat: LocalChat;
  /** The caller makes it. Every request must carry `Authorization: Bearer <token>`. */
  readonly token: string;
  /** Default: a free port. The address is always 127.0.0.1. */
  readonly port?: number;
}

export interface Headless {
  readonly url: string;
  close(): Promise<void>;
}

const MIB = 1024 * 1024;
const BODY_LIMIT = MIB;
/** T3 accepts 80 MB of images in one message, and base64 adds a third. */
const SEND_BODY_LIMIT = 128 * MIB;
/** Bytes that may wait for a slow reader, on top of the largest single line. */
const QUEUE_LIMIT = 4 * MIB;
const HEARTBEAT_MS = 15_000;
const STALLED_MS = 60_000;

const STATUS: Record<LocalChatErrorCode, number> = {
  invalid: 400,
  not_found: 404,
  refused: 409,
  unsupported: 422,
  not_implemented: 501,
  disconnected: 503,
};

type Group = Exclude<keyof LocalChat, "connectionState" | "onConnectionState" | "close">;

/** Takes a callback, so it has its own route. */
const STREAMED = "streamed";

/**
 * The only methods that a request can reach, with the kinds of their arguments: string, number, boolean,
 * object, array; `?` marks an optional one. A method that is in types.ts but not here is a type error.
 */
export const METHODS = {
  threads: {
    list: "", watch: STREAMED, create: "o", get: "s", loadEarlier: "s", rename: "ss", regenerateTitle: "s", setArchived: "sb", setPinned: "sb",
    delete: "s", fork: "o", mergeBack: "s", dropUnused: "s", search: "s",
  },
  stream: { open: STREAMED },
  turns: {
    send: "so", stop: "s", stopSubagent: "ss", resumeQueue: "s", cancelQueued: "ss", editQueued: "sss", promoteQueued: "ss", reorderQueued: "sss?", setModel: "so",
    setPermissionMode: "ss", setInteractionMode: "ss",
  },
  approvals: { answerApproval: "so", answerQuestion: "so", dismissQuestion: "ss" },
  checkpoints: { list: "s", diff: "snn", rewindOptions: "ss", rewind: "so" },
  worktrees: { listRefs: "s", create: "o", remove: "o", info: "s", move: "ss", fastCheckout: "b?", watchSetup: STREAMED },
  chatSettings: { get: "", change: "o" },
  textGeneration: { get: "", set: "o" },
  keepAwake: { set: "b" },
  organise: { setDone: "sb", snooze: "ss?", setGroup: "ss?", setTag: "ssb", settings: "", changeSettings: "o" },
  slashCommands: { list: "ss?" },
  models: { list: "s", listClis: "", preferences: "", setFavorite: "ssb", setDefault: "o?" },
  providers: { list: "", watch: STREAMED, refresh: "s?", save: "o", remove: "s", searchRegistry: "s", startUpdate: "s", updateState: "s", signIn: STREAMED, signOut: "s", setUsageAccess: "ss", setOrder: "a" },
  usage: { limits: "", context: "s", accounts: "", redeemReset: "ss?" },
  terminal: { open: STREAMED },
  suggestions: { watch: STREAMED, enabled: "b?" },
  mcp: { register: "so", unregister: "s", serverName: "s", failures: "", signIn: "o", signInFinished: "o" },
  mcpScope: { get: "o", setChat: "so", setFolder: "so" },
  import: { scan: "o?", import: "a", used: "s" },
  handoff: { linked: "", options: "s", start: "sss?", retry: "s", cancel: "s", watch: STREAMED },
  homeWidgets: { watch: STREAMED, track: "o", refresh: "sss", dismiss: "s", remove: "s" },
  storage: { database: "" },
  managedPolicy: { get: "" },
  changes: { turns: "so", repositories: "s", preview: "so", commits: "ss?s?" },
  git: { watchStatus: STREAMED, watchRepositories: STREAMED, run: STREAMED, createBranch: "ss", switchBranch: "ss", pull: "s", init: "s" },
  pullRequests: { watchLinks: STREAMED, link: "ss", unlink: "ss", setWatching: "ssb", resolve: "ss", prepare: "o" },
  pullReviews: {
    list: "", locate: "ss?", get: "ob?", watch: STREAMED, merge: "oo", run: "oo", comment: "os", reply: "oss", setResolved: "osb", setViewed: "osb", submitReview: "oo",
  },
  reviewGuides: { get: "o", write: "o", settings: "", changeSettings: "o" },
  issues: {
    list: "o", get: "sb?", olderComments: "ss", choices: "s", create: "o", edit: "so", comment: "ss", setState: "ss", setLabels: "sa", setAssignees: "sa",
    states: "a", watchLinks: STREAMED, link: "ss", unlink: "ss", templates: "s", react: "so",
  },
  issueTrackers: { list: "", connect: "o", disconnect: "o", bind: "o" },
  files: { list: "ss?", find: "ss", searchText: "so", read: "ss", save: "so" },
  media: { readFile: "ss", attachments: "s", readAttachment: "o" },
  devices: { watch: STREAMED, setUp: "", refresh: "", setAgentsAllowed: "b", start: "o", stop: "o", picture: "o", openScreen: STREAMED },
  phoneAccess: { watch: STREAMED, setNetworkAccess: "b", setTailscale: "o", createLink: "o", cancelLink: "s", revokeDevice: "s", revokeAllDevices: "" },
  diagnostics: { read: "b?", stopProcess: "ns", openLogs: "" },
  wrapped: { read: "s" },
  workflows: {
    enabled: "b?", watch: STREAMED, watchCount: STREAMED, run: "s", runOfChat: "s", answer: "ssss?", resume: "s", cancel: "s", files: "", saveFile: "ss", deleteFile: "s",
  },
} as const satisfies { readonly [G in Group]: { readonly [M in keyof Required<LocalChat[G]>]: string } };

const SESSION_METHODS: Readonly<Record<string, string>> = { reply: "o", cancel: "", write: "s", resize: "nn", close: "" };

const KINDS: Readonly<Record<string, (value: unknown) => boolean>> = {
  s: (value) => typeof value === "string",
  n: (value) => typeof value === "number",
  b: (value) => typeof value === "boolean",
  o: (value) => typeof value === "object" && value !== null && !Array.isArray(value),
  a: Array.isArray,
};

/** An answer that comes from this API and not from the adapter. */
class HttpError extends Error {
  readonly status: number;
  readonly code: string;
  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

interface Session {
  readonly target: SignInSession | TerminalSession | GitRunSession | DeviceScreenSession;
  /** Ends the line stream. The session itself is already over. */
  finish(): void;
}

export async function startHeadless({ chat, token, port = 0 }: HeadlessOptions): Promise<Headless> {
  if (!token) throw new LocalChatError("invalid", "startHeadless needs a token.");
  const expected = digest(`Bearer ${token}`);
  const sessions = new Map<string, Session>();
  const leaving = new Set<Promise<unknown>>();
  const streams = new Map<OpenChat, string>();
  let hosts: ReadonlyArray<string> = [];

  const handle = async (request: IncomingMessage, response: ServerResponse): Promise<void> => {
    // A web page can reach 127.0.0.1, also through its own DNS name. It always shows itself here.
    if (!hosts.includes(request.headers.host ?? "")) throw new HttpError(403, "forbidden", "Unknown Host header.");
    if (request.headers.origin !== undefined) throw new HttpError(403, "forbidden", "Browsers cannot use this API.");
    if (!timingSafeEqual(digest(request.headers.authorization ?? ""), expected)) {
      throw new HttpError(401, "unauthorized", "Wrong or missing token.");
    }
    const [version, first = "", second = "", third, ...rest] = pathOf(request);
    const unknown = () => new HttpError(404, "not_found", "Unknown method or path.");
    const repository = first === "watch" && second === "git" ? rest.shift() : undefined;
    if (version !== "v1" || rest.length > 0) throw unknown();

    if (request.method === "GET") {
      const subscribe = subscription(chat, streams, first, second, third, repository);
      if (!subscribe) throw unknown();
      return follow(response, subscribe);
    }
    if (request.method !== "POST") throw new HttpError(405, "method_not_allowed", "Use GET or POST.");

    if (first === "session") {
      const session = sessions.get(second);
      const kinds = third !== undefined && Object.hasOwn(SESSION_METHODS, third) ? SESSION_METHODS[third] : undefined;
      if (!session || kinds === undefined || !(third! in session.target)) throw unknown();
      const args = checkArguments(await readArguments(request, BODY_LIMIT), kinds);
      await invoke(session.target, third!, args);
      if (third === "cancel" || third === "close") session.finish();
      return answer(response, 200, { result: null });
    }

    if (first === "stream" && second === "loadEarlier" && third === undefined) {
      const [chatId] = checkArguments(await readArguments(request, BODY_LIMIT), "s") as [string];
      const open = [...streams].filter(([, name]) => name === chatId);
      if (open.length === 0) throw new LocalChatError("not_found", "This chat has no open stream.");
      await Promise.all(open.map(([stream]) => stream.loadEarlier()));
      return answer(response, 200, { result: null });
    }

    const methods: Readonly<Record<string, string>> | undefined = Object.hasOwn(METHODS, first) ? METHODS[first as Group] : undefined;
    const kinds = methods && Object.hasOwn(methods, second) ? methods[second] : undefined;
    if (kinds === undefined || third !== undefined) throw unknown();
    const route = `${first}/${second}`;
    if (route === "providers/signIn") {
      const [account] = checkArguments(await readArguments(request, BODY_LIMIT), "s") as [string];
      return openSession(response, (emit) => chat.providers.signIn(account, emit), (session) => session.cancel(), (step: SignInStep) => step.type === "done" || step.type === "failed");
    }
    if (route === "devices/openScreen") {
      const [input] = checkArguments(await readArguments(request, BODY_LIMIT), "o") as [Parameters<LocalChat["devices"]["openScreen"]>[0]];
      return openSession(response, (emit) => chat.devices.openScreen(input, emit), (session) => session.detach(), (event: DeviceScreenEvent) => event.type === "ended");
    }
    if (route === "terminal/open") {
      const [input] = checkArguments(await readArguments(request, BODY_LIMIT), "o") as [Parameters<LocalChat["terminal"]["open"]>[0]];
      return openSession(response, (emit) => chat.terminal.open(input, emit), (session) => session.detach(), (output: { readonly type: string }) => output.type === "exit");
    }
    if (route === "git/run") {
      const [input] = checkArguments(await readArguments(request, BODY_LIMIT), "o") as [Parameters<LocalChat["git"]["run"]>[0]];
      return openSession(response, (emit) => chat.git.run(input, emit), (session) => session.detach(), (event: GitRunEvent) => event.type === "done" || event.type === "failed");
    }
    if (kinds === STREAMED) throw unknown();
    const args = checkArguments(await readArguments(request, route in WITH_FILES ? SEND_BODY_LIMIT : BODY_LIMIT), kinds);
    if (route in WITH_FILES) args[1] = WITH_FILES[route as keyof typeof WITH_FILES](args[1] as Record<string, unknown>);
    answer(response, 200, { result: (await invoke(chat[first as Group], second, args)) ?? null });
  };

  /** A session cannot start again by itself, so a reader that is too slow loses it. */
  const openSession = async <S extends SignInSession | TerminalSession | GitRunSession | DeviceScreenSession, V>(
    response: ServerResponse,
    open: (emit: (value: V) => void) => Promise<S>,
    leave: (session: S) => unknown,
    isLast: (value: V) => boolean,
  ): Promise<void> => {
    const early: V[] = [];
    const id = randomUUID();
    let lines: Lines | undefined;
    let over = false;
    const finish = () => {
      over = true;
      sessions.delete(id);
      lines?.end();
    };
    const send = (value: V) => {
      if (over) return;
      if (lines!.write({ type: "value", value })) return void response.destroy();
      if (isLast(value)) finish();
    };
    const session = await open((value) => (lines ? send(value) : early.push(value)));
    const left = () => {
      if (over) return;
      over = true;
      sessions.delete(id);
      const done = (async () => leave(session))().catch(() => {});
      leaving.add(done);
      void done.then(() => leaving.delete(done));
    };
    if (response.destroyed) return left();
    response.once("close", left);
    sessions.set(id, { target: session, finish });
    lines = new Lines(response);
    lines.write({ type: "session", id });
    early.forEach(send);
  };

  const server = createServer((request, response) => {
    response.on("error", () => {}); // The reader went away; "close" does the work.
    handle(request, response).catch((error: unknown) => {
      if (response.headersSent) return response.destroy();
      const known = describe(error);
      if (known.status === 500) console.error(`headless: ${request.method} ${request.url?.split("/", 4).join("/")} failed:`, error);
      answer(response, known.status, { error: known.body });
      // Reads the rest of the body. A close with unread data resets the connection, and the caller can lose the answer.
      request.resume();
    });
  });
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, "127.0.0.1", resolve);
  });
  const { port: bound } = server.address() as AddressInfo;
  hosts = [`127.0.0.1:${bound}`, `localhost:${bound}`];
  return {
    url: `http://127.0.0.1:${bound}`,
    async close() {
      const closed = new Promise<void>((resolve) => server.close(() => resolve()));
      server.closeAllConnections();
      await closed;
      await new Promise((resolve) => setImmediate(resolve)); // Lets the "close" events of the responses run.
      await Promise.all(leaving);
    },
  };
}

type Subscribe = (emit: (line: unknown) => void) => Unsubscribe;

function subscription(chat: LocalChat, streams: Map<OpenChat, string>, kind: string, name: string, chatId: string | undefined, repository?: string): Subscribe | undefined {
  const value = (emit: (line: unknown) => void) => (item: unknown) => emit({ type: "value", value: item });
  const failure = (emit: (line: unknown) => void) => (error: LocalChatError) => emit({ type: "error", error });
  if (kind === "stream" && name && chatId === undefined) {
    return (emit) => {
      emit({ type: "connection", state: chat.connectionState });
      const open = chat.stream.open(name, emit);
      streams.set(open, name);
      return () => {
        streams.delete(open);
        open();
      };
    };
  }
  if (kind !== "watch") return undefined;
  if (name === "worktrees" && chatId) return (emit) => chat.worktrees.watchSetup(chatId, value(emit), failure(emit));
  if (name === "git" && chatId) return (emit) => chat.git.watchStatus(chatId, value(emit), failure(emit), repository);
  if (name === "repositories" && chatId) return (emit) => chat.git.watchRepositories(chatId, value(emit), failure(emit));
  if (name === "pullRequests" && chatId) return (emit) => chat.pullRequests.watchLinks(chatId, value(emit), failure(emit));
  if (name === "handoff" && chatId) return (emit) => chat.handoff.watch(chatId, value(emit), failure(emit));
  if (name === "issues" && chatId) return (emit) => chat.issues.watchLinks(chatId, value(emit), failure(emit));
  if (name === "suggestions" && chatId) {
    return (emit) => chat.suggestions.watch(chatId, value(emit), failure(emit));
  }
  if (chatId !== undefined) return undefined;
  if (name === "threads") return (emit) => chat.threads.watch(value(emit), failure(emit));
  if (name === "pullReviews") return (emit) => chat.pullReviews.watch(value(emit), failure(emit));
  if (name === "workflows") return (emit) => chat.workflows.watch(value(emit), failure(emit));
  if (name === "workflowCount") return (emit) => chat.workflows.watchCount(value(emit), failure(emit));
  if (name === "providers") return (emit) => chat.providers.watch(value(emit), failure(emit));
  if (name === "homeWidgets") return (emit) => chat.homeWidgets.watch(value(emit), failure(emit));
  if (name === "devices") return (emit) => chat.devices.watch(value(emit), failure(emit));
  if (name === "phoneAccess") return (emit) => chat.phoneAccess.watch(value(emit), failure(emit));
  if (name === "connection") {
    return (emit) => {
      value(emit)(chat.connectionState);
      return chat.onConnectionState(value(emit));
    };
  }
  return undefined;
}

/**
 * Sends a subscription to one reader. A reader that is too slow loses the subscription, not the request:
 * it starts again when the queue is empty, and its first line (a snapshot or a full list) replaces what the reader missed.
 */
function follow(response: ServerResponse, subscribe: Subscribe): void {
  let current = 0;
  let lines: Lines | undefined;
  let unsubscribe: Unsubscribe | undefined;
  const halt = () => {
    current++;
    unsubscribe?.();
    unsubscribe = undefined;
  };
  const start = () => {
    const mine = ++current;
    if (lines) lines.largest = 0;
    const stop = subscribe((line) => {
      if (mine !== current) return;
      lines ??= new Lines(response);
      const full = lines.write(line);
      if ((line as { type?: string }).type === "error") {
        halt();
        lines.end();
      } else if (full) {
        halt();
        response.once("drain", () => !response.destroyed && start());
      }
    });
    if (mine === current) unsubscribe = stop;
    else stop();
    lines ??= new Lines(response);
  };
  response.once("close", halt);
  if (!response.destroyed) start();
}

/** NDJSON with a heartbeat. It drops a reader that takes nothing for a minute. */
class Lines {
  largest = 0;
  readonly #response: ServerResponse;
  readonly #timer: NodeJS.Timeout;
  #blockedSince: number | undefined;

  constructor(response: ServerResponse) {
    this.#response = response;
    response.writeHead(200, { "content-type": "application/x-ndjson", "cache-control": "no-store" });
    response.flushHeaders();
    response.on("drain", () => (this.#blockedSince = undefined));
    this.#timer = setInterval(() => {
      if (!response.writableNeedDrain) return void this.write({ type: "heartbeat" });
      this.#blockedSince ??= Date.now();
      if (Date.now() - this.#blockedSince >= STALLED_MS) response.destroy();
    }, HEARTBEAT_MS);
    response.once("close", () => clearInterval(this.#timer));
  }

  /** True when too much waits for the reader. */
  write(line: unknown): boolean {
    if (this.#response.writableEnded || this.#response.destroyed) return false;
    const text = Buffer.from(`${JSON.stringify(line, (_key, value) => (value instanceof Error ? describe(value).body : value))}\n`);
    this.largest = Math.max(this.largest, text.length);
    this.#response.write(text);
    return this.#response.writableLength > this.largest + QUEUE_LIMIT;
  }

  end(): void {
    clearInterval(this.#timer);
    this.#response.end();
  }
}

function describe(error: unknown): { status: number; body: { code: string; message: string; t3Tag?: string; reason?: string } } {
  if (error instanceof HttpError) return { status: error.status, body: { code: error.code, message: error.message } };
  if (error instanceof LocalChatError) {
    return { status: STATUS[error.code], body: { code: error.code, message: error.message, ...(error.t3Tag ? { t3Tag: error.t3Tag } : {}), ...(error.reason ? { reason: error.reason } : {}) } };
  }
  // The text of an unexpected error can hold paths or secrets. Only the local log gets it.
  return { status: 500, body: { code: "internal", message: "The chat engine failed." } };
}

function digest(text: string): Buffer {
  return createHash("sha256").update(text).digest();
}

function pathOf(request: IncomingMessage): string[] {
  try {
    return request.url!.split("?", 1)[0]!.split("/").slice(1).map(decodeURIComponent);
  } catch {
    throw new HttpError(400, "invalid", "The path is not valid.");
  }
}

async function readArguments(request: IncomingMessage, limit: number): Promise<unknown[]> {
  const tooLarge = () => new HttpError(413, "too_large", `The request is larger than ${limit} bytes.`);
  if (Number(request.headers["content-length"] ?? 0) > limit) throw tooLarge();
  const chunks: Buffer[] = [];
  let size = 0;
  // Not `for await`: leaving that loop destroys the socket, and the caller would never see the 413.
  await new Promise<void>((resolve, reject) => {
    request.on("data", (chunk: Buffer) => {
      size += chunk.length;
      if (size <= limit) return void chunks.push(chunk);
      chunks.length = 0;
      reject(tooLarge());
    });
    request.once("end", resolve);
    request.once("close", () => reject(new HttpError(400, "invalid", "The request ended early.")));
  });
  let body: unknown;
  try {
    body = JSON.parse(Buffer.concat(chunks).toString("utf8"));
  } catch {
    throw new HttpError(400, "invalid", "The body is not JSON.");
  }
  if (!Array.isArray(body)) throw new HttpError(400, "invalid", "The body must be a JSON array of arguments.");
  return body;
}

function checkArguments(args: unknown[], kinds: string): unknown[] {
  const expected = kinds.match(/[a-z]\??/g) ?? [];
  const fits = args.length <= expected.length && expected.every((kind, index) => (kind.endsWith("?") && args[index] === undefined) || KINDS[kind[0]!]!(args[index]));
  if (!fits) throw new HttpError(400, "invalid", "Wrong number or kind of arguments.");
  return args;
}

/** JSON has no bytes: `data` of an attachment is base64. */
function toFiles(files: unknown): ReadonlyArray<unknown> {
  try {
    return (files as ReadonlyArray<{ data: string }>).map((file) => ({ ...file, data: Uint8Array.fromBase64(file.data) }));
  } catch {
    throw new HttpError(400, "invalid", "Each attachment needs base64 `data`.");
  }
}

/** The methods that take files. A message has one list, and an answer has one for each question. */
const WITH_FILES = {
  "turns/send": (input: Record<string, unknown>) => (input["attachments"] === undefined ? input : { ...input, attachments: toFiles(input["attachments"]) }),
  "approvals/answerQuestion": (input: Record<string, unknown>) =>
    input["attachments"] === undefined
      ? input
      : { ...input, attachments: Object.fromEntries(Object.entries(input["attachments"] as object).map(([question, files]) => [question, toFiles(files)])) },
};

async function invoke(target: object, method: string, args: unknown[]): Promise<unknown> {
  return (target as Record<string, (...args: unknown[]) => unknown>)[method]!(...args);
}

function answer(response: ServerResponse, status: number, body: unknown): void {
  if (response.destroyed) return;
  response.writeHead(status, { "content-type": "application/json", "cache-control": "no-store" });
  response.end(JSON.stringify(body));
}
