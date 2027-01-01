/**
 * A door for other agent apps on this computer to T3's own MCP server. Off until the user opens it, and only on 127.0.0.1.
 * It passes on the MCP server and its sign-in, and nothing else of T3. T3 shows its own web page to ask for a permission.
 * Here that page is a short text, and the question goes to Skynet's settings.
 */
import { randomUUID } from "node:crypto";
import { readFileSync, renameSync, writeFileSync } from "node:fs";
import { createServer, request as httpRequest, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import type { Context } from "./context.ts";
import { postToEngine } from "./engine-http.ts";
import { LINK_ACCESS, LocalChatError, type OutsideAppRequest, type OutsideAppsApi, type OutsideAppsState } from "./types.ts";

const LOOPBACK = "127.0.0.1";
/** After the ports of `exposure.ts`. An app stores the address, so the port stays the same. */
const FIRST_PORT = 48200;
const LAST_PORT = 48259;
const WAIT_MS = 10 * 60_000;
const MOST_REQUESTS = 5;
const WAIT_PATH = "/skynet/wait/";
const PASSED = new Set([
  "/mcp",
  "/.well-known/oauth-protected-resource",
  "/.well-known/oauth-protected-resource/mcp",
  "/.well-known/oauth-authorization-server",
  "/oauth/mcp/register",
  "/oauth/mcp/token",
  "/oauth/mcp/revoke",
]);
const HOP_BY_HOP = new Set(["connection", "keep-alive", "proxy-connection", "transfer-encoding", "upgrade", "te", "trailer"]);

interface Saved {
  readonly enabled: boolean;
  readonly port?: number;
}

interface Waiting extends OutsideAppRequest {
  readonly query: string;
  readonly authorization: Readonly<Record<string, string>>;
  readonly timer: ReturnType<typeof setTimeout>;
  answering: boolean;
  redirectTo?: string;
}

const TEXTS = {
  wait: { he: "כדי לחבר את האפליקציה, פתחו את ההגדרות ב-Skynet ואשרו אותה.", en: "To connect the app, open the settings in Skynet and allow it." },
  over: { he: "הבקשה הסתיימה. התחילו שוב מהאפליקציה.", en: "This request ended. Start again from the app." },
  bad: { he: "הבקשה של האפליקציה לא תקינה.", en: "The app sent a request that is not valid." },
} as const;

function page(request: IncomingMessage, response: ServerResponse, status: number, text: keyof typeof TEXTS, refresh?: string): void {
  const language = /^\s*(he|iw)\b/i.test(request.headers["accept-language"] ?? "") ? "he" : "en";
  response.writeHead(status, {
    "content-type": "text/html; charset=utf-8",
    "cache-control": "no-store",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
    "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
    ...(refresh ? { refresh: `2;url=${refresh}` } : {}),
  });
  response.end(
    `<!doctype html><html lang="${language}" dir="${language === "he" ? "rtl" : "ltr"}"><meta charset="utf-8"><title>Skynet</title>` +
      `<style>:root{color-scheme:light dark}body{font:16px/1.6 system-ui;margin:20vh auto;max-width:28rem;padding:0 1.5rem;text-align:center}</style><p>${TEXTS[text][language]}</p></html>`,
  );
}

function plain(response: ServerResponse, status: number): void {
  response.writeHead(status, { "cache-control": "no-store" });
  response.end();
}

function redirect(response: ServerResponse, location: string): void {
  response.writeHead(302, { location, "cache-control": "no-store", "referrer-policy": "no-referrer" });
  response.end();
}

function read(path: string): Saved {
  try {
    const value = JSON.parse(readFileSync(path, "utf8")) as Partial<Saved> | null;
    const port = value?.port;
    return { enabled: value?.enabled === true, ...(Number.isInteger(port) && port! >= 1024 && port! <= 65_535 ? { port: port! } : {}) };
  } catch {
    return { enabled: false };
  }
}

/** Without `file`, the choice lasts until the engine stops. */
export function createOutsideApps({ connection }: Pick<Context, "connection">, file?: string): { readonly api: OutsideAppsApi; close(): Promise<void> } {
  let saved: Saved = file ? read(file) : { enabled: false };
  let server: Server | undefined;
  let port: number | undefined;
  let portTaken = false;
  let closed = false;
  const waiting = new Map<string, Waiting>();
  const listeners = new Set<(state: OutsideAppsState) => void>();

  const state = (): OutsideAppsState => ({
    enabled: saved.enabled,
    url: server ? `http://${LOOPBACK}:${port}/mcp` : null,
    portTaken,
    requests: [...waiting.values()].filter((one) => one.redirectTo === undefined).map(({ id, name, returnsTo }) => ({ id, name, returnsTo })),
  });
  const tell = () => {
    for (const listener of [...listeners]) listener(state());
  };
  const save = (next: Saved) => {
    saved = next;
    if (!file) return;
    writeFileSync(`${file}.new`, JSON.stringify(next), { mode: 0o600 });
    renameSync(`${file}.new`, file);
  };
  const forget = (one: Waiting) => {
    clearTimeout(one.timer);
    waiting.delete(one.id);
  };

  const host = () => `${LOOPBACK}:${port}`;
  const target = () => new URL(connection.http.baseUrl);

  /** T3 takes its own address from the `Host` header, and `fetch` cannot set one. */
  const askEngine = (path: string, body: unknown) =>
    new Promise<{ readonly status: number; readonly value: Record<string, unknown> }>((resolve, reject) => {
      const { hostname, port: enginePort } = target();
      const out = httpRequest({ hostname, port: enginePort, path, method: "POST", headers: { host: host(), "content-type": "application/json" }, timeout: 15_000 }, (answer) => {
        const parts: Buffer[] = [];
        answer.on("data", (part: Buffer) => parts.push(part));
        answer.on("error", reject);
        answer.on("end", () => {
          try {
            resolve({ status: answer.statusCode ?? 500, value: JSON.parse(Buffer.concat(parts).toString() || "{}") as Record<string, unknown> });
          } catch {
            reject(new LocalChatError("disconnected", "T3 did not answer."));
          }
        });
      });
      out.on("timeout", () => out.destroy(new Error("timeout")));
      out.on("error", (cause) => reject(new LocalChatError("disconnected", "T3 did not answer.", { cause })));
      out.end(JSON.stringify(body));
    });

  function pass(request: IncomingMessage, response: ServerResponse): void {
    const { hostname, port: enginePort } = target();
    const headers = Object.fromEntries(Object.entries(request.headers).filter(([name]) => !HOP_BY_HOP.has(name)));
    // A browser on this computer must not lend its T3 session to an app.
    delete headers["cookie"];
    const out = httpRequest({ hostname, port: enginePort, path: request.url, method: request.method, headers }, (answer) => {
      const kept = Object.entries(answer.headers).filter(([name]) => !HOP_BY_HOP.has(name) && name !== "set-cookie");
      response.writeHead(answer.statusCode ?? 502, Object.fromEntries(kept));
      answer.pipe(response);
      answer.on("error", () => response.destroy());
    });
    out.on("error", () => (response.headersSent ? response.destroy() : plain(response, 502)));
    response.on("close", () => out.destroy());
    request.pipe(out);
  }

  async function authorize(request: IncomingMessage, response: ServerResponse, url: URL): Promise<void> {
    const known = () => [...waiting.values()].find((one) => one.query === url.search);
    const before = known();
    if (before) return redirect(response, WAIT_PATH + before.id);
    const door = server;
    const authorization = Object.fromEntries(url.searchParams);
    const { status, value } = await askEngine("/oauth/mcp/approval", authorization);
    if (typeof value["redirectTo"] === "string") return redirect(response, value["redirectTo"]);
    if (status !== 200 || typeof value["clientName"] !== "string" || typeof value["redirectHost"] !== "string") return page(request, response, 400, "bad");
    // The user can close the door, and the app can ask again, while T3 answers.
    if (!door || server !== door) return plain(response, 503);
    const same = known();
    if (same) return redirect(response, WAIT_PATH + same.id);
    if (waiting.size >= MOST_REQUESTS) return plain(response, 429);
    const id = randomUUID();
    const timer = setTimeout(() => {
      waiting.delete(id);
      tell();
    }, WAIT_MS);
    timer.unref();
    waiting.set(id, { id, name: value["clientName"], returnsTo: value["redirectHost"], query: url.search, authorization, timer, answering: false });
    tell();
    redirect(response, WAIT_PATH + id);
  }

  async function handle(request: IncomingMessage, response: ServerResponse): Promise<void> {
    // Another name for 127.0.0.1 is a web page that tries to get in. An app is no web page, so it has no `Origin`.
    if (request.headers.host !== host()) return plain(response, 421);
    if (request.headers.origin !== undefined) return plain(response, 403);
    const url = new URL(request.url ?? "/", `http://${host()}`);
    if (PASSED.has(url.pathname)) return pass(request, response);
    if (request.method !== "GET") return plain(response, 404);
    if (url.pathname === "/oauth/mcp/authorize") return authorize(request, response, url);
    if (url.pathname.startsWith(WAIT_PATH)) {
      const one = waiting.get(url.pathname.slice(WAIT_PATH.length));
      if (!one) return page(request, response, 410, "over");
      if (one.redirectTo === undefined) return page(request, response, 200, "wait", url.pathname);
      forget(one);
      return redirect(response, one.redirectTo);
    }
    plain(response, 404);
  }

  const listen = (wanted: number) =>
    new Promise<Server | undefined>((resolve, reject) => {
      const next = createServer((request, response) => {
        response.on("error", () => {});
        handle(request, response).catch(() => (response.headersSent ? response.destroy() : plain(response, 502)));
      });
      next.once("error", (error: NodeJS.ErrnoException) => (error.code === "EADDRINUSE" ? resolve(undefined) : reject(error)));
      next.listen(wanted, LOOPBACK, () => resolve(next));
    });

  async function open(): Promise<void> {
    if (server) return;
    for (let next = saved.port ?? FIRST_PORT; next <= (saved.port ?? LAST_PORT); next++) {
      const made = await listen(next);
      if (!made) continue;
      if (closed) return void made.close();
      server = made;
      port = next;
      portTaken = false;
      return;
    }
    portTaken = true;
    throw new LocalChatError("refused", "Another program has the port.", { reason: "port_taken" });
  }

  async function shut(): Promise<void> {
    const old = server;
    server = undefined;
    for (const one of [...waiting.values()]) forget(one);
    if (!old) return;
    const done = new Promise<void>((resolve) => old.close(() => resolve()));
    old.closeAllConnections();
    await done;
  }

  /** Two fast clicks must not open two doors. */
  let last: Promise<unknown> = Promise.resolve();
  const inOrder = (work: () => Promise<void>): Promise<void> => {
    const result = last.then(work);
    last = result.catch(() => {});
    return result;
  };
  if (saved.enabled) {
    void inOrder(open).catch((error: unknown) => console.warn("outside-apps: not open:", (error as Error).message)).finally(tell);
  }

  async function answer(requestId: string, decide: () => Promise<object>): Promise<void> {
    const one = waiting.get(requestId);
    if (!one || one.redirectTo !== undefined || one.answering) throw new LocalChatError("not_found", "This request is not open.");
    one.answering = true;
    try {
      const { status, value } = await askEngine("/oauth/mcp/decision", { authorization: one.authorization, decision: await decide() });
      if (status !== 200 || typeof value["redirectTo"] !== "string") throw new LocalChatError("refused", `T3 refused the answer (${status}).`);
      one.redirectTo = value["redirectTo"];
      tell();
    } finally {
      one.answering = false;
    }
  }

  const api: OutsideAppsApi = {
    watch(onChange) {
      listeners.add(onChange);
      onChange(state());
      return () => void listeners.delete(onChange);
    },
    setEnabled: (enabled) =>
      inOrder(async () => {
        try {
          if (enabled) await open();
          else {
            await shut();
            portTaken = false;
          }
          save({ enabled, ...(port ?? saved.port ? { port: port ?? saved.port! } : {}) });
        } finally {
          tell();
        }
      }),
    async allow(requestId, access) {
      if (!LINK_ACCESS.includes(access)) throw new LocalChatError("invalid", "The access does not fit.");
      await answer(requestId, async () => {
        const { credential } = await postToEngine<{ credential: string }>(connection, "/api/auth/pairing-token", { label: "App sign-in", access });
        return { _tag: "pairing-code", access, code: credential };
      });
    },
    deny: (requestId) => answer(requestId, async () => ({ _tag: "deny" })),
  };
  return {
    api,
    async close() {
      closed = true;
      await last;
      await shut();
    },
  };
}
