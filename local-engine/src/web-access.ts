/**
 * Skynet's own web screens for a browser that signed in with a pairing link, as T3's server sends T3's web app.
 *
 * It is a second listener beside T3's. It runs only while the access setting lets other devices in. It knows no account:
 * T3 trades the code of the link for a session, and holds its scopes, its end and its place in the list of devices.
 * While a browser works, one T3 socket of its session stays open here. T3 closes that socket when somebody revokes the
 * session or when it ends, and then every open answer of the browser ends too.
 *
 * The app's frontend and backend stay on this computer. They get the requests from here without the browser's cookies and
 * tokens. The backend also gets a secret and the scopes, and allows only what T3 allows for these scopes.
 */
import { createServer, request as httpRequest, type IncomingHttpHeaders, type IncomingMessage, type OutgoingHttpHeaders, type ServerResponse } from "node:http";
import { isIP, type AddressInfo } from "node:net";
import { hostname } from "node:os";
import { Effect, layerRemoteHttpClient, Layer, Logger, manageTailscaleServe, ManagedRuntime, netLayer, nodeServicesLayer, ORCHESTRATION_PROTOCOL_QUERY_PARAM, ORCHESTRATION_PROTOCOL_VERSION, readTailscaleServeRootHolder, resolveRemoteWebSocketConnectionUrl } from "./t3.ts";
import type { BrowserAccess } from "./exposure.ts";
import type { PhoneAccessApi } from "./types.ts";
import { webPortOf } from "./web-port.ts";

export interface WebTarget {
  /** The app's frontend, on this computer. */
  readonly pages: string;
  /** The app's backend, on this computer. */
  readonly api: string;
  /** The backend takes the scopes of a browser only together with this. */
  readonly secret: string;
}

export interface WebAccessOptions {
  readonly target: WebTarget;
  /** The T3 server, on this computer. */
  readonly engine: string;
  readonly host: string;
  readonly port: number;
  /** The names of this computer that T3 tells to other devices. Addresses in numbers are always good. */
  readonly names: () => Iterable<string>;
  readonly log: (message: string) => void;
  /** How long T3's socket of a quiet browser stays open. */
  readonly idleMs?: number;
}

export interface WebAccess {
  readonly port: number;
  close(): Promise<void>;
}

const LOOPBACK = new Set(["127.0.0.1", "localhost", "[::1]"]);
const API_PREFIX = "/_api";
const SESSION_PATH = "/api/auth/session";
const CODE_LIMIT = 4096;
const T3_MS = 15_000;
const IDLE_MS = 60_000;
/** The token goes into a header of T3's, so it holds only the characters of a token. */
const TOKEN = /^[\w.~+/=-]{16,4096}$/;
/** What the sign-in page needs. T3's server has the page, because it is one of the pages of `guest/`. */
const SIGN_IN_FILES = new Set(["/skynet-browser.js", "/skynet.css", "/skynet.png"]);
/** What goes on from the browser. All else stays here: its tokens, its other cookies, and headers that only this process may set. */
const REQUEST_HEADERS = /^(?:accept|accept-language|accept-encoding|content-type|content-length|user-agent|range|if-none-match|if-modified-since|if-range|last-event-id|rsc|next-(?:router-[a-z-]+|url|hmr-refresh)|sec-ch-ua-mobile)$/;
/** How the pages look. No sign-in. */
const COOKIES = new Set(["app_locale", "app_color_theme", "app_browser_prefs", "app_device_prefs"]);
/** What belongs to one connection, to the sign-in, or to the address of the app on this computer. */
const DROPPED = /^(?:connection|keep-alive|proxy-.*|te|trailer|transfer-encoding|upgrade|set-cookie|strict-transport-security|access-control-.*|location)$/;

interface Session {
  readonly scopes: readonly string[];
  readonly expiresAt: number;
  readonly answers: Set<ServerResponse>;
  idle?: NodeJS.Timeout | undefined;
  readonly socket: WebSocket;
  /** The next request signs in again. */
  readonly forget: () => void;
}

interface SessionState {
  readonly authenticated?: boolean;
  /** T3's full list of the scopes. `scopes` has only the older ones. */
  readonly permissions?: readonly string[];
  readonly scopes?: readonly string[];
  readonly expiresAt?: string;
}

class Refusal extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

const isLoopback = (address: string | undefined): boolean => address === "::1" || /^(?:::ffff:)?127\./.test(address ?? "");

const checkTarget = (address: string): URL => {
  const url = new URL(address);
  if (url.protocol !== "http:" || !LOOPBACK.has(url.hostname)) throw new Error("The app's pages and its API must be on this computer.");
  return url;
};

/** `Host` without its port. An address in numbers keeps no brackets. */
function hostOf(header: string | undefined): string | undefined {
  const url = URL.parse(`http://${header ?? ""}`);
  if (!header || !url || url.host !== header.toLowerCase().replace(/:80$/, "") || url.username || url.pathname !== "/") return undefined;
  return url.hostname.replace(/^\[|\]$/g, "").replace(/\.$/, "");
}

/** The path as the app reads it. Forms that could look different to the app are refused. */
function addressOf(request: IncomingMessage): URL {
  const raw = request.url ?? "";
  if (!raw.startsWith("/") || raw.startsWith("//") || /[\\\0]/.test(raw)) throw new Refusal(400, "address");
  const url = URL.parse(raw, "http://app");
  let path: string;
  try {
    path = decodeURIComponent(url!.pathname);
  } catch {
    throw new Refusal(400, "address");
  }
  if (/\/\/|[\\\0]/.test(path) || /(?:^|\/)\.{1,2}(?:\/|$)/.test(path) || url!.pathname.split("/")[1]!.includes("%")) throw new Refusal(400, "address");
  return url!;
}

function cookiesOf(header: string | undefined): Map<string, string> {
  const pairs = (header ?? "").split(";").map((part) => part.trim()).filter((part) => part.includes("="));
  return new Map(pairs.map((part) => [part.slice(0, part.indexOf("=")), part.slice(part.indexOf("=") + 1)]));
}

/** T3 lists the browser under this address. Only Tailscale on this computer may name another one than its own. */
function browserAddress(request: IncomingMessage): string {
  const peer = request.socket.remoteAddress;
  const named = isLoopback(peer) ? String(request.headers["x-forwarded-for"] ?? "").split(",").at(-1)!.trim() : "";
  return isIP(named) ? named : (peer ?? "127.0.0.1");
}

function send(response: ServerResponse, status: number, body: unknown, headers: OutgoingHttpHeaders = {}): void {
  if (response.headersSent) return void response.destroy();
  response.writeHead(status, { "content-type": "application/json", "cache-control": "no-store", "x-content-type-options": "nosniff", ...headers });
  response.end(JSON.stringify(body));
}

async function readCode(request: IncomingMessage): Promise<string> {
  let text = "";
  for await (const chunk of request.setEncoding("utf8")) {
    text += chunk;
    if (text.length > CODE_LIMIT) throw new Refusal(413, "code");
  }
  const credential = (() => {
    try {
      return (JSON.parse(text) as { credential?: unknown } | null)?.credential;
    } catch {
      return undefined;
    }
  })();
  if (typeof credential !== "string" || !credential) throw new Refusal(400, "code");
  return credential;
}

export async function startWebAccess({ target, engine, host, port, names, log, idleMs = IDLE_MS }: WebAccessOptions): Promise<WebAccess> {
  const pages = checkTarget(target.pages);
  const api = checkTarget(target.api);
  const ownName = hostname().toLowerCase();
  /** One sign-in per token. Nothing is kept longer than T3's socket, so T3 decides on each new one. */
  const sessions = new Map<string, Promise<Session | undefined>>();
  let cookieName = "";

  const isOwnHost = (name: string): boolean =>
    isIP(name) !== 0 || name === "localhost" || name === ownName || name === `${ownName.replace(/\.local$/, "")}.local` || [...names()].some((other) => other.toLowerCase() === name);

  async function open(token: string, forget: () => void): Promise<Session | undefined> {
    const answer = await fetch(new URL(SESSION_PATH, engine), { headers: { authorization: `Bearer ${token}` }, redirect: "error", signal: AbortSignal.timeout(T3_MS) });
    if (!answer.ok) {
      await answer.body?.cancel();
      if (answer.status === 401 || answer.status === 403) return undefined;
      throw new Error(`T3 answered ${answer.status}.`);
    }
    const state = (await answer.json()) as SessionState;
    const expiresAt = Date.parse(state.expiresAt ?? "");
    if (state.authenticated !== true || !(expiresAt > Date.now())) return undefined;
    const ticket = await Effect.runPromise(
      resolveRemoteWebSocketConnectionUrl({ wsBaseUrl: engine.replace(/^http/, "ws"), httpBaseUrl: engine, bearerToken: token }).pipe(Effect.provide(layerRemoteHttpClient(fetch))),
    );
    const address = new URL(ticket);
    address.searchParams.set(ORCHESTRATION_PROTOCOL_QUERY_PARAM, String(ORCHESTRATION_PROTOCOL_VERSION));
    const socket = new WebSocket(address);
    const session: Session = { scopes: state.permissions ?? state.scopes ?? [], expiresAt, answers: new Set(), socket, forget };
    await new Promise<void>((resolve, reject) => {
      const limit = setTimeout(() => socket.close(), T3_MS);
      socket.addEventListener("open", () => (clearTimeout(limit), resolve()), { once: true });
      socket.addEventListener("close", () => (clearTimeout(limit), reject(new Error("T3 closed the socket."))), { once: true });
      socket.addEventListener("error", () => {});
    });
    // The browser can be gone before its first answer begins, and no answer then starts the timer.
    rest(session);
    socket.addEventListener("close", () => end(session), { once: true });
    if (socket.readyState !== WebSocket.OPEN) end(session);
    return session;
  }

  function end(session: Session): void {
    session.forget();
    clearTimeout(session.idle);
    for (const answer of session.answers) answer.destroy();
  }

  function rest(session: Session): void {
    clearTimeout(session.idle);
    session.idle = setTimeout(() => session.socket.close(), idleMs);
    session.idle.unref();
  }

  function start(token: string): Promise<Session | undefined> {
    // A newer sign-in of the same browser stays.
    const forget = () => void (sessions.get(token) === opening && sessions.delete(token));
    const opening = open(token, forget);
    sessions.set(token, opening);
    opening.then((session) => session ?? forget(), forget);
    return opening;
  }

  async function sessionOf(request: IncomingMessage): Promise<Session | undefined> {
    const token = cookiesOf(request.headers.cookie).get(cookieName);
    if (!token || !TOKEN.test(token)) return undefined;
    for (let tries = 0; tries < 2; tries++) {
      const session = await (sessions.get(token) ?? start(token));
      if (!session) return undefined;
      if (session.socket.readyState === WebSocket.OPEN) {
        if (session.expiresAt > Date.now()) return session;
        session.socket.close();
        end(session);
        return undefined;
      }
      // An idle socket closes, or T3 ended it. T3 tells which: after a revoke it opens no new one.
      session.forget();
    }
    return undefined;
  }

  /** The sign-in page and its files, which hold no data of this computer. */
  async function sendSignInFile(response: ServerResponse, path: string, status = 200): Promise<void> {
    const file = await fetch(new URL(path, engine), { redirect: "error", signal: AbortSignal.timeout(T3_MS) });
    const body = Buffer.from(await file.arrayBuffer());
    if (!file.ok) throw new Error(`T3 answered ${file.status}.`);
    response.writeHead(status, {
      "content-type": file.headers.get("content-type") ?? "application/octet-stream",
      "cache-control": "no-store",
      "content-security-policy": "default-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'",
      "referrer-policy": "no-referrer",
      "x-content-type-options": "nosniff",
    });
    response.end(body);
  }

  async function signIn(request: IncomingMessage, response: ServerResponse): Promise<void> {
    const credential = await readCode(request);
    const answer = await fetch(new URL("/api/auth/browser-session", engine), {
      method: "POST",
      headers: { "content-type": "application/json", "user-agent": request.headers["user-agent"] ?? "", "x-forwarded-for": browserAddress(request) },
      body: JSON.stringify({ credential }),
      redirect: "error",
      signal: AbortSignal.timeout(T3_MS),
    });
    if (!answer.ok) {
      await answer.body?.cancel();
      throw answer.status < 500 ? new Refusal(401, "code") : new Error(`T3 answered ${answer.status}.`);
    }
    const { expiresAt } = (await answer.json()) as SessionState;
    const token = /^[^=;]+=([^;]+)/.exec(answer.headers.getSetCookie()[0] ?? "")?.[1];
    const seconds = Math.floor((Date.parse(expiresAt ?? "") - Date.now()) / 1000);
    if (!token || !TOKEN.test(token) || !(seconds > 0)) throw new Error("T3 gave no session.");
    const secure = isLoopback(request.socket.remoteAddress) && request.headers["x-forwarded-proto"] === "https";
    send(response, 200, {}, { "set-cookie": `${cookieName}=${token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=${seconds}${secure ? "; Secure" : ""}` });
  }

  function forward(request: IncomingMessage, response: ServerResponse, session: Session, to: URL, path: string, added: OutgoingHttpHeaders): void {
    const headers: OutgoingHttpHeaders = { host: to.host };
    for (const [name, value] of Object.entries(request.headers as IncomingHttpHeaders)) if (REQUEST_HEADERS.test(name)) headers[name] = value;
    const isApi = to === api;
    const look = isApi ? "" : [...cookiesOf(request.headers.cookie)].filter(([name]) => COOKIES.has(name)).map(([name, value]) => `${name}=${value}`).join("; ");
    if (look) headers["cookie"] = look;
    clearTimeout(session.idle);
    session.answers.add(response);
    const onward = httpRequest({ host: to.hostname.replace(/^\[|\]$/g, ""), port: to.port, method: request.method, path, headers: { ...headers, ...added } }, (answer) => {
      const sent: OutgoingHttpHeaders = {};
      for (const [name, value] of Object.entries(answer.headers)) if (!DROPPED.test(name)) sent[name] = value;
      const moved = answer.headers.location && URL.parse(answer.headers.location, to);
      if (moved && moved.origin === to.origin) sent["location"] = (isApi ? API_PREFIX : "") + moved.pathname + moved.search + moved.hash;
      sent["x-content-type-options"] = "nosniff";
      // On this computer the API has its own origin. Here a file from a chat must not run as a page of the app.
      if (isApi) Object.assign(sent, { "content-security-policy": "sandbox", "x-frame-options": "DENY" });
      response.writeHead(answer.statusCode ?? 502, sent);
      // A watch that says nothing yet is open all the same.
      response.flushHeaders();
      answer.pipe(response);
      answer.once("error", () => response.destroy());
    });
    onward.once("error", () => (response.headersSent ? response.destroy() : send(response, 502, { code: "unreachable" })));
    response.once("close", () => {
      onward.destroy();
      session.answers.delete(response);
      if (session.answers.size === 0) rest(session);
    });
    request.pipe(onward);
  }

  async function answer(request: IncomingMessage, response: ServerResponse): Promise<void> {
    const name = hostOf(request.headers.host);
    // Another site can point its own name at this computer. Its page would then pass every check below.
    if (!name || !isOwnHost(name)) throw new Refusal(421, "host");
    const url = addressOf(request);
    // Node sends the body of a GET or DELETE of no stated length as it is, and the app would read it as a next request.
    if (request.headers["transfer-encoding"] !== undefined) throw new Refusal(411, "length");
    const path = url.pathname;
    const reads = request.method === "GET" || request.method === "HEAD";
    const { origin } = request.headers;
    if (origin === undefined ? !reads : URL.parse(origin)?.host !== URL.parse(`http://${request.headers.host}`)?.host && origin !== `https://${request.headers.host}`) throw new Refusal(403, "origin");
    const site = request.headers["sec-fetch-site"];
    const opensPage = reads && request.headers["sec-fetch-mode"] === "navigate" && request.headers["sec-fetch-dest"] === "document";
    if (site !== undefined && site !== "same-origin" && site !== "none" && !opensPage) throw new Refusal(403, "site");

    if (path === "/pair") {
      if (request.method === "POST") return signIn(request, response);
      if (!reads) throw new Refusal(405, "method");
      return sendSignInFile(response, "/browser/");
    }
    if (reads && SIGN_IN_FILES.has(path)) return sendSignInFile(response, path);

    const session = await sessionOf(request);
    if (response.destroyed) return;
    if (!session) {
      // What the sign-in library of the pages reads as "signed out".
      if (path === SESSION_PATH && reads) return send(response, 200, null);
      if (reads && !path.startsWith(`${API_PREFIX}/`) && request.headers.accept?.includes("text/html")) return sendSignInFile(response, "/browser/", 401);
      throw new Refusal(401, "session");
    }
    if (path.startsWith(`${API_PREFIX}/`)) {
      return forward(request, response, session, api, path.slice(API_PREFIX.length) + url.search, { "x-skynet-paired": target.secret, "x-skynet-paired-scopes": session.scopes.join(" ") });
    }
    if (!reads) throw new Refusal(405, "method");
    if (/^\/api(?:\/|$)/i.test(path) && path !== SESSION_PATH) throw new Refusal(403, "route");
    // The pages hold the full sign-in of the local window. This makes them hold none.
    forward(request, response, session, pages, path + url.search, { "x-skynet-paired": "1", "x-skynet-paired-scopes": session.scopes.join(" ") });
  }

  const server = createServer((request, response) => {
    answer(request, response).catch((error: unknown) => {
      if (error instanceof Refusal) return send(response, error.status, { code: error.message }, { connection: "close" });
      log(`The web screens did not answer: ${error instanceof Error ? error.message : "unknown"}`);
      send(response, 502, { code: "unreachable" }, { connection: "close" });
    });
  });
  // No page of the app opens a socket through here.
  server.on("upgrade", (_request, socket) => socket.destroy());
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, host, resolve);
  });
  const { port: listening } = server.address() as AddressInfo;
  // Cookies do not know ports, so two engines on one computer need two names.
  cookieName = `skynet_paired_${listening}`;

  return {
    port: listening,
    async close() {
      const closed = new Promise<void>((resolve) => server.close(() => resolve()));
      server.closeAllConnections();
      for (const opening of sessions.values()) void opening.then((session) => session?.socket.close(), () => {});
      await closed;
    },
  };
}

export interface WebScreensOptions extends Pick<WebAccessOptions, "target" | "engine" | "log"> {
  /** What T3's server got for its own listener. */
  readonly access: { readonly host: string; readonly tailscaleServePort?: number };
  readonly phoneAccess: Pick<PhoneAccessApi, "watch">;
  readonly publish?: typeof serveOnTailscale;
  /** Gets the state of the screens, for the person who makes a pairing link. */
  readonly tell: (state: BrowserAccess) => void;
}

/** Opens the screens where T3's own listener is open to other devices, one port rule away. Without such a listener nothing starts. */
export async function openWebScreens({ target, engine, log, access, phoneAccess, publish = serveOnTailscale, tell }: WebScreensOptions): Promise<{ close(): Promise<void> } | undefined> {
  const { host, tailscaleServePort } = access;
  if (LOOPBACK.has(host) && tailscaleServePort === undefined) {
    tell({ browser: "none" });
    return undefined;
  }
  let names: string[] = [];
  const stopNames = phoneAccess.watch(
    ({ addresses }) => void (names = addresses.flatMap(({ url }) => URL.parse(url)?.hostname ?? [])),
    (error) => log(`The names of this computer are not known: ${error.message}`),
  );
  try {
    const screens = await startWebAccess({ target, engine, host, port: webPortOf(Number(new URL(engine).port)), names: () => names, log });
    // The local network does not wait for the Tailscale command, and the phone app does not wait for either.
    tell({ browser: "open", ...(tailscaleServePort === undefined ? {} : { browserTailscale: "starting" }) });
    let closed = false;
    let published: boolean | undefined;
    const serve = tailscaleServePort === undefined ? undefined : publish(screens.port, webPortOf(tailscaleServePort), (works) => {
      if (closed || works === published) return;
      published = works;
      tell({ browser: "open", ...(works ? {} : { browserTailscale: "failed" }) });
      log(works ? "Tailscale published the web screens." : "Tailscale did not publish the web screens.");
    });
    return {
      async close() {
        closed = true;
        stopNames();
        await Promise.all([screens.close(), serve?.close()]);
      },
    };
  } catch (error) {
    stopNames();
    // T3's phone app works without the screens.
    tell({ browser: (error as NodeJS.ErrnoException).code === "EADDRINUSE" ? "port_in_use" : "none" });
    log(`The web screens did not start: ${error instanceof Error ? error.message : "unknown"}`);
    return undefined;
  }
}

/** As often as T3 repairs the address (TAILSCALE_SERVE_REPAIR_INTERVAL). */
const TAILSCALE_CHECK_MS = 30_000;

/**
 * Publishes the listener on this computer's Tailscale address, by T3's own rules, and tells each result.
 * T3 repairs a lost address by itself, but tells that only its log. So this also asks Tailscale who has the port, with T3's own question.
 */
export function serveOnTailscale(localPort: number, servePort: number, tell: (works: boolean) => void, checkMs = TAILSCALE_CHECK_MS): { close(): Promise<void> } {
  const check = readTailscaleServeRootHolder(servePort, { host: "127.0.0.1", port: localPort }).pipe(
    Effect.map((holder) => holder === "ours"),
    Effect.orElseSucceed(() => false),
    Effect.map(tell),
  );
  const serve = Effect.gen(function* () {
    tell(yield* manageTailscaleServe({ localPort, servePort }));
    yield* Effect.sleep(checkMs).pipe(Effect.andThen(check), Effect.forever, Effect.forkScoped);
  });
  const runtime = ManagedRuntime.make(Layer.effectDiscard(serve).pipe(Layer.provide(Layer.mergeAll(nodeServicesLayer, netLayer)), Layer.provide(Logger.layer([]))));
  runtime.runPromise(Effect.void).catch(() => tell(false));
  return { close: () => runtime.dispose() };
}
