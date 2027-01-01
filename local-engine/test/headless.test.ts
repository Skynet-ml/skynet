/** The HTTP API: first its own rules with a stand-in LocalChat, then real chats on a real T3 server. */
import assert from "node:assert/strict";
import { mkdirSync, readFileSync } from "node:fs";
import { request as httpRequest } from "node:http";
import { connect } from "node:net";
import { join } from "node:path";
import { after, before, describe, test } from "node:test";
import { METHODS, startHeadless, type Headless } from "../src/headless.ts";
import { LocalChatError, openLocalChat, type ChatUpdate, type LinkedFilePiece, type LinkedStartInput, type LocalChat, type QuestionAnswer, type SendInput, type Sidecar } from "../src/index.ts";
import { FAKE_ACCOUNT, startTestSidecar } from "./harness.ts";

const token = "t".repeat(40);
type Line = { type: string; [key: string]: any };

function call(url: string, path: string, args: unknown, headers: Record<string, string> = {}) {
  return fetch(`${url}/v1/${path}`, { method: "POST", headers: { authorization: `Bearer ${token}`, ...headers }, body: JSON.stringify(args) });
}

/** Status and code of an answer. */
async function outcome(response: Response): Promise<[number, string | undefined]> {
  return [response.status, ((await response.json()) as { error?: { code: string } }).error?.code];
}

/** Reads one line stream. */
async function lines(url: string, path: string, init: RequestInit = {}) {
  const abort = new AbortController();
  const response = await fetch(`${url}/v1/${path}`, { headers: { authorization: `Bearer ${token}` }, signal: abort.signal, ...init });
  assert.equal(response.status, 200);
  const seen: Line[] = [];
  let ended = false;
  let wake = () => {};
  void (async () => {
    let rest = "";
    for await (const chunk of response.body!.pipeThrough(new TextDecoderStream())) {
      const parts = (rest + chunk).split("\n");
      rest = parts.pop()!;
      seen.push(...parts.map((part) => JSON.parse(part) as Line));
      wake();
    }
  })().catch(() => {}).finally(() => { ended = true; wake(); });
  const until = async (match: (line: Line) => boolean, index = 0): Promise<Line> => {
    const deadline = Date.now() + 30_000;
    for (;;) {
      const found = seen.filter(match)[index];
      if (found) return found;
      if (ended || Date.now() > deadline) throw new Error(`Line not found. Got ${JSON.stringify(seen).slice(-2000)}`);
      await new Promise<void>((resolve) => { wake = resolve; setTimeout(resolve, 500); });
    }
  };
  return { seen, until, close: () => abort.abort(), isEnded: () => ended };
}

async function eventually(check: () => boolean, what: string, seen = () => ""): Promise<void> {
  for (let tries = 0; tries < 200; tries++) {
    if (check()) return;
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  assert.fail(`${what} ${seen()}`);
}

/** The type check of `METHODS` sees only the groups of LocalChat. This reads every `*Api` interface, also a new one. */
test("the method list has every method of types.ts, and every stream has a route", async () => {
  const source = readFileSync(new URL("../src/types.ts", import.meta.url), "utf8");
  const declared = [...source.matchAll(/^export interface (\w+)Api\b[^{]*\{\n(.*?)^\}/gms)].flatMap(([, name, body]) =>
    [...body!.matchAll(/^  (?:readonly )?(\w+)\??\s*[(<:]/gm)].map(([, method]) => `${name![0]!.toLowerCase()}${name!.slice(1)}.${method}`));
  const all = Object.entries(METHODS).flatMap(([group, methods]) => Object.entries(methods).map(([method, kinds]) => [`${group}.${method}`, kinds] as const));
  assert.ok(declared.includes("models.listClis") && declared.includes("suggestions.watch"));
  assert.deepEqual(all.map(([name]) => name).sort(), declared.sort());

  const routes: Record<string, [string, string, unknown[]?]> = {
    "stream.open": ["GET", "stream/x"],
    "threads.watch": ["GET", "watch/threads"],
    "providers.watch": ["GET", "watch/providers"],
    "providers.watchInstall": ["GET", "watch/install/x"],
    "schedules.watch": ["GET", "watch/schedules"],
    "worktrees.watchSetup": ["GET", "watch/worktrees/x"],
    "suggestions.watch": ["GET", "watch/suggestions/x"],
    "handoff.watch": ["GET", "watch/handoff/x"],
    "homeWidgets.watch": ["GET", "watch/homeWidgets"],
    "browser.watchServers": ["GET", "watch/browserServers"],
    "browser.watchPages": ["GET", "watch/browserPages/x"],
    "browser.openView": ["POST", "browser/openView", [{}]],
    "issues.watchLinks": ["GET", "watch/issues/x"],
    "git.watchStatus": ["GET", "watch/git/x"],
    "git.watchRepositories": ["GET", "watch/repositories/x"],
    "git.watchBranch": ["GET", "watch/branch/x"],
    "keybindings.watch": ["GET", "watch/keybindings"],
    "pullRequests.watchLinks": ["GET", "watch/pullRequests/x"],
    "pullReviews.watch": ["GET", "watch/pullReviews"],
    "git.run": ["POST", "git/run", [{}]],
    "providers.signIn": ["POST", "providers/signIn", ["x"]],
    "terminal.open": ["POST", "terminal/open", [{}]],
    "workflows.watch": ["GET", "watch/workflows"],
    "workflows.watchCount": ["GET", "watch/workflowCount"],
    "devices.watch": ["GET", "watch/devices"],
    "phoneAccess.watch": ["GET", "watch/phoneAccess"],
    "projects.watchClones": ["GET", "watch/clones"],
    "projectCopies.watch": ["GET", "watch/projectCopies"],
    "outsideApps.watch": ["GET", "watch/outsideApps"],
    "sshComputers.watch": ["GET", "watch/sshComputers"],
    "visuals.watchTheme": ["POST", "visuals/watchTheme", ["x", {}]],
    "agentTheme.watch": ["GET", "watch/agentTheme"],
    "connect.watch": ["GET", "watch/connect"],
    "guestLinks.watch": ["GET", "watch/guestLinks/x"],
    "movedChat.watch": ["GET", "watch/movedChat/x"],
    "linkedSchedules.watch": ["GET", "watch/linkedSchedules/x"],
    "devices.openScreen": ["POST", "devices/openScreen", [{}]],
    "toolRelay.open": ["POST", "toolRelay/open", [{}]],
    "deviceTools.openEvents": ["POST", "deviceTools/openEvents", [{}]],
  };
  assert.deepEqual(Object.keys(routes).sort(), all.filter(([, kinds]) => kinds === "streamed").map(([name]) => name).sort());
  const group = new Proxy({}, { get: () => () => () => {} });
  const api = await startHeadless({ token, chat: new Proxy({}, { get: () => group }) as LocalChat });
  try {
    for (const [name, [method, path, args]] of Object.entries(routes)) {
      const response = await fetch(`${api.url}/v1/${path}`, { method, headers: { authorization: `Bearer ${token}` }, ...(args ? { body: JSON.stringify(args) } : {}) });
      assert.equal(response.status, 200, name);
      await response.body!.cancel();
    }
  } finally {
    await api.close();
  }
});

describe("rules of the API", () => {
  const log: unknown[] = [];
  let emit: (update: ChatUpdate) => void = () => {};
  let opened = 0;
  let open = 0;
  let step: (step: any) => void = () => {};
  let suggest: (text?: string) => void = () => {};
  const stub = {
    connectionState: "connected",
    onConnectionState: () => () => {},
    threads: {
      get: async (id: string) => { throw new LocalChatError(id as never, "no", { t3Tag: "Tag" }); },
      list: async () => { throw new Error("secret /path"); },
      rename: async (...args: unknown[]) => void log.push(args),
    },
    stream: {
      open: (_id: string, onUpdate: typeof emit) => {
        opened++; open++;
        emit = onUpdate;
        onUpdate({ type: "snapshot", snapshot: { opened } as never });
        return () => void open--;
      },
    },
    suggestions: {
      watch: (chatId: string, onChange: (value: unknown) => void, onError: (error: LocalChatError) => void) => {
        onChange(null);
        suggest = (text) => (text === undefined ? onError(new LocalChatError("not_found", "gone")) : onChange({ turnId: chatId, text }));
        return () => void log.push("suggestions left");
      },
    },
    turns: { send: async (_id: string, input: SendInput) => void log.push(input) },
    movedChat: { addFile: async (_id: string, piece: LinkedFilePiece) => void log.push(piece) },
    computerLinks: { connect: async (code: string) => { throw new TypeError(`Bad ${code}`); }, start: async (input: LinkedStartInput) => void log.push(input) },
    mcp: { finishServerSignIn: async (input: { callbackUrl: string }) => { throw new TypeError(`Bad ${input.callbackUrl}`); } },
    approvals: { answerQuestion: async (_id: string, input: QuestionAnswer) => void log.push(input) },
    providers: {
      signIn: async (account: string, onStep: typeof step) => {
        step = onStep;
        onStep({ type: "browser", url: "https://example.invalid" });
        return { reply: async (input: unknown) => void log.push(["reply", account, input]), cancel: async () => void log.push("cancel") };
      },
    },
  } as unknown as LocalChat;
  let api: Headless;
  before(async () => { api = await startHeadless({ chat: stub, token }); });
  after(() => api.close());

  const raw = (headers: Record<string, string>) =>
    new Promise<number>((resolve, reject) => {
      const request = httpRequest(`${api.url}/v1/threads/rename`, { method: "POST", headers }, (response) => { response.resume(); resolve(response.statusCode!); });
      request.once("error", reject);
      request.end(JSON.stringify(["a", "b"]));
    });

  test("refuses a wrong token, an Origin and a foreign Host", async () => {
    const authorization = `Bearer ${token}`;
    log.length = 0;
    assert.equal(await raw({}), 401);
    assert.equal(await raw({ authorization: "Bearer wrong" }), 401);
    assert.equal(await raw({ authorization, origin: "http://localhost:3000" }), 403);
    assert.equal(await raw({ authorization, origin: "null" }), 403);
    assert.equal(await raw({ authorization, host: "evil.example" }), 403);
    assert.equal(await raw({ authorization, host: `127.0.0.1:1` }), 403);
    assert.deepEqual(log, []);
    assert.equal(await raw({ authorization }), 200);
    assert.equal(await raw({ authorization, host: `localhost:${new URL(api.url).port}` }), 200);
  });

  test("reaches only the fixed methods with the right arguments", async () => {
    for (const path of ["threads/constructor", "constructor/x", "__proto__/toString", "close", "threads/watch", "stream/open", "threads/rename/x", "session/x/reply", "%zz/x"]) {
      const [status] = await outcome(await call(api.url, path, []));
      assert.ok(status === 404 || (path === "%zz/x" && status === 400), `${path} ${status}`);
    }
    for (const args of [{}, ["a"], ["a", 1], ["a", "b", "c"], [null, "b"]]) {
      assert.deepEqual(await outcome(await call(api.url, "threads/rename", args)), [400, "invalid"]);
    }
    assert.equal((await fetch(`${api.url}/v1/threads/list`, { method: "PUT", headers: { authorization: `Bearer ${token}` } })).status, 405);
  });

  test("streams reply suggestions of one chat", async () => {
    log.length = 0;
    for (const headers of [{}, { authorization: `Bearer ${token}`, origin: "http://localhost:3000" }]) {
      const refused = await fetch(`${api.url}/v1/watch/suggestions/a`, { headers });
      assert.ok(refused.status === 401 || refused.status === 403);
      await refused.body!.cancel();
    }
    assert.equal((await fetch(`${api.url}/v1/watch/suggestions`, { headers: { authorization: `Bearer ${token}` } })).status, 404);
    const first = await lines(api.url, "watch/suggestions/a%2Fb");
    await first.until((line) => line.type === "value" && line["value"] === null);
    suggest("Run the tests");
    assert.deepEqual((await first.until((line) => line["value"]?.text !== undefined))["value"], { turnId: "a/b", text: "Run the tests" });
    first.close();
    await eventually(() => log.includes("suggestions left"), "unsubscribe");
    const second = await lines(api.url, "watch/suggestions/a");
    suggest();
    assert.equal((await second.until((line) => line.type === "error"))["error"].code, "not_found");
    await eventually(second.isEnded, "end after the error");
  });

  test("maps errors and hides unexpected ones", async (t) => {
    const codes = { invalid: 400, not_found: 404, refused: 409, unsupported: 422, not_implemented: 501, disconnected: 503 };
    for (const [code, status] of Object.entries(codes)) assert.deepEqual(await outcome(await call(api.url, "threads/get", [code])), [status, code]);
    t.mock.method(console, "error", () => {});
    const response = await call(api.url, "threads/list", []);
    assert.equal(response.status, 500);
    assert.doesNotMatch(await response.text(), /secret/);
  });

  test("an unexpected error of a call with a code or a key does not reach the log", async (t) => {
    const written: string[] = [];
    t.mock.method(console, "error", (...parts: unknown[]) => void written.push(parts.map((part) => (part instanceof Error ? part.stack : String(part))).join(" ")));
    assert.equal((await call(api.url, "computerLinks/connect", ["pairing-code-1"])).status, 500);
    assert.equal((await call(api.url, "mcp/finishServerSignIn", [{ name: "a", folder: null, callbackUrl: "http://localhost/?code=code-2" }])).status, 500);
    assert.equal(written.length, 2);
    assert.match(written[0]!, /computerLinks\/connect failed: TypeError/);
    assert.doesNotMatch(written.join("\n"), /pairing-code-1|code-2/);
  });

  test("limits the body, and takes attachments as base64", async () => {
    assert.deepEqual(await outcome(await call(api.url, "threads/rename", ["a", "x".repeat(1024 * 1024)])), [413, "too_large"]);
    log.length = 0;
    const data = Buffer.alloc(3 * 1024 * 1024, 7);
    const input = { messageId: "m", text: "t", attachments: [{ name: "a", mimeType: "image/png", data: data.toString("base64") }] };
    assert.equal((await call(api.url, "turns/send", ["a", input])).status, 200);
    assert.deepEqual(Buffer.from((log[0] as SendInput).attachments![0]!.data), data);
    const bad = { ...input, attachments: [{ name: "a", mimeType: "b", data: "***" }] };
    assert.deepEqual(await outcome(await call(api.url, "turns/send", ["a", bad])), [400, "invalid"]);
    log.length = 0;
    const piece = { uploadId: "u", name: "a.zip", mimeType: "application/zip", sizeBytes: data.length, offset: 0 };
    log.length = 0;
    assert.equal((await call(api.url, "movedChat/addFile", ["a", { ...piece, data: data.toString("base64") }])).status, 200);
    const { data: got, ...rest } = log[0] as LinkedFilePiece;
    assert.deepEqual([rest, Buffer.from(got)], [piece, data]);
    assert.deepEqual(await outcome(await call(api.url, "movedChat/addFile", ["a", { ...piece, data: "***" }])), [400, "invalid"]);
    log.length = 0;
    assert.equal((await call(api.url, "computerLinks/start", [input])).status, 200);
    assert.deepEqual(Buffer.from((log[0] as LinkedStartInput).attachments![0]!.data), data);
    log.length = 0;
    const reply = { requestId: "r", answers: {}, attachments: { why: input.attachments } };
    assert.equal((await call(api.url, "approvals/answerQuestion", ["a", reply])).status, 200);
    assert.deepEqual(Buffer.from((log[0] as QuestionAnswer).attachments!["why"]![0]!.data), data);
    assert.deepEqual(await outcome(await call(api.url, "approvals/answerQuestion", ["a", { ...reply, attachments: { why: bad.attachments } }])), [400, "invalid"]);
  });

  test("a chunked body cannot pass the limit", async () => {
    const status = await new Promise<number>((resolve, reject) => {
      const request = httpRequest(`${api.url}/v1/threads/rename`, { method: "POST", headers: { authorization: `Bearer ${token}` } }, (response) => { response.resume(); resolve(response.statusCode!); });
      request.once("error", reject);
      for (let index = 0; index < 20; index++) request.write(Buffer.alloc(100_000, 32));
      request.end();
    });
    assert.equal(status, 413);
  });

  test("an error line is the last line, and a closed request unsubscribes", async () => {
    const first = await lines(api.url, "stream/a");
    await first.until((line) => line.type === "snapshot");
    assert.equal(first.seen[0]!.type, "connection");
    emit({ type: "error", error: new LocalChatError("not_found", "gone") });
    assert.deepEqual((await first.until((line) => line.type === "error")).error, { code: "not_found", message: "gone" });
    await eventually(() => first.isEnded() && open === 0, "stream stays open");
    const second = await lines(api.url, "stream/a");
    await second.until((line) => line.type === "snapshot");
    assert.equal(open, 1);
    second.close();
    await eventually(() => open === 0, "no unsubscribe");
  });

  test("a sign-in session: early steps, reply, cancel by a closed request, end after done", async () => {
    log.length = 0;
    const init = { method: "POST", body: JSON.stringify(["acct"]), headers: { authorization: `Bearer ${token}` } };
    const first = await lines(api.url, "providers/signIn", init);
    const { id } = await first.until((line) => line.type === "session");
    assert.equal((await first.until((line) => line.type === "value")).value.type, "browser");
    assert.equal((await call(api.url, `session/${id}/reply`, [{ confirm: true }])).status, 200);
    assert.equal((await call(api.url, `session/${id}/write`, ["x"])).status, 404);
    first.close();
    await eventually(() => log.includes("cancel"), "no cancel");
    assert.deepEqual(log[0], ["reply", "acct", { confirm: true }]);
    assert.equal((await call(api.url, `session/${id}/reply`, [{}])).status, 404);
    log.length = 0;
    const second = await lines(api.url, "providers/signIn", init);
    await second.until((line) => line.type === "value");
    step({ type: "done" });
    await eventually(() => second.isEnded(), "no end after done");
    assert.deepEqual(log, []);
  });

  /** A reader that takes nothing until `resume`. */
  const slowReader = async () => {
    const before = opened;
    const socket = connect(Number(new URL(api.url).port), "127.0.0.1");
    socket.on("error", () => {});
    socket.pause();
    socket.write(`GET /v1/stream/a HTTP/1.1\r\nHost: ${new URL(api.url).host}\r\nAuthorization: Bearer ${token}\r\n\r\n`);
    await eventually(() => opened === before + 1, "not opened");
    return socket;
  };
  const flood = () => {
    let sent = 0;
    const frame = { type: "frame", turnId: null, sequence: 0, frame: { text: "x".repeat(64 * 1024) } } as never;
    while (open > 0 && sent < 1000) { emit(frame); sent++; }
    return sent;
  };

  test("a slow reader stops its subscription, then starts again with a snapshot", async () => {
    const socket = await slowReader();
    const sent = flood();
    assert.ok(sent < 200, `${sent} frames of 64 KiB waited in memory`);
    assert.equal(open, 0);
    const before = opened;
    let tail = "";
    socket.on("data", (chunk) => (tail = (tail + chunk.toString()).slice(-4000)));
    socket.resume();
    await eventually(() => opened === before + 1, "not opened again");
    await eventually(() => tail.includes(`"opened":${opened}`), "no new snapshot");
    socket.destroy();
    await eventually(() => open === 0, "no unsubscribe");
  });

  test("heartbeat, and a stuck reader is dropped", async (t) => {
    t.mock.timers.enable({ apis: ["setInterval", "Date"] });
    const reader = await lines(api.url, "stream/a");
    t.mock.timers.tick(15_000);
    await reader.until((line) => line.type === "heartbeat");
    reader.close();
    await eventually(() => open === 0, "no unsubscribe");
    const socket = await slowReader();
    flood();
    let closed = false;
    socket.once("close", () => (closed = true));
    for (let index = 0; index < 6; index++) t.mock.timers.tick(15_000);
    socket.resume();
    await eventually(() => closed, "still connected");
  });
});

describe("real T3 server", () => {
  let sidecar: Sidecar;
  let chat: LocalChat;
  let api: Headless;
  let folder: string;
  before(async () => {
    const started = await startTestSidecar();
    sidecar = started.sidecar;
    folder = join(started.baseDir, "project");
    mkdirSync(folder);
    // With the file, the guard of the pending imports is in place, as in the app.
    chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, stateFile: join(started.baseDir, "adapter.json") });
    api = await startHeadless({ chat, token });
  });
  after(async () => {
    await api?.close();
    await chat?.close();
    await sidecar?.stop();
  });
  const input = (id: string) => ({ id, folder, title: id, model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" });
  const ok = async (path: string, args: unknown[]) => {
    const response = await call(api.url, path, args);
    const body = (await response.json()) as { result: any };
    assert.equal(response.status, 200, `${path} ${JSON.stringify(body)}`);
    return body.result;
  };
  const isFrame = (event: string) => (line: Line) => line.type === "frame" && line["frame"].event === event;

  test("many chats at once: create, stream, approve, finish", async () => {
    const watching = await lines(api.url, "watch/threads");
    // The first chat of a folder also makes its T3 project, here for all of them at once.
    const ids = Array.from({ length: 6 }, (_, index) => `chat-${index}`);
    await Promise.all(ids.map(async (id) => {
      assert.equal((await ok("threads/create", [input(id)])).id, id);
      const [one, two] = await Promise.all([lines(api.url, `stream/${id}`), lines(api.url, `stream/${id}`)]);
      await Promise.all([one, two].map((view) => view.until((line) => line.type === "snapshot")));
      assert.equal(await ok("turns/send", [id, { messageId: `m-${id}`, text: `[[say:I am ${id}]][[tool:ls]]` }]), null);
      const asked = await one.until(isFrame("pending_approval"));
      await ok("approvals/answerApproval", [id, { requestId: asked["frame"].data.id, decision: "accept" }]);
      for (const view of [one, two]) {
        await view.until(isFrame("turn_end"));
        const text = view.seen.filter(isFrame("message_patch")).map((line) => line["frame"].data.chunk).join("");
        assert.match(text, new RegExp(`I am ${id}`));
        view.close();
      }
    }));
    await watching.until((line) => line.type === "value" && ids.every((id) => line["value"].some((entry: { id: string }) => entry.id === id)));
    watching.close();
  });

  test("a change of the permission mode with the arguments of Skynet's backend", async () => {
    await ok("threads/create", [input("mode")]);
    const mode = async () => (await ok("threads/list", [])).find((entry: { id: string }) => entry.id === "mode").permissionMode;
    // `own_modes.py` sends these four. The last one must arrive: with another mode than the chat has, the answer tells the chat's.
    assert.equal(await ok("turns/setPermissionMode", ["mode", "full-access", true, "approval-required"]), null);
    assert.equal(await mode(), "full-access");
    assert.equal(await ok("turns/setPermissionMode", ["mode", "approval-required", true, "auto"]), "full-access");
    assert.equal(await mode(), "approval-required");
    assert.deepEqual(await outcome(await call(api.url, "turns/setPermissionMode", ["mode", "full-access", true, "approval-required", "more"])), [400, "invalid"]);
    assert.equal(await mode(), "approval-required");
  });

  test("a browser that may not change accounts signs nobody out, on whatever way the message comes", async () => {
    await ok("threads/create", [input("no-sign-out")]);
    const rights = { "x-skynet-no-sign-out": "1" };
    const send = (text: string, headers?: Record<string, string>) => call(api.url, "turns/send", ["no-sign-out", { messageId: `m-${Math.random()}`, text }], headers);
    // T3 trims as JavaScript does, so a byte order mark and other spaces around the word still sign out.
    for (const text of ["/logout", "\ufeff/logout", " \u00a0\ufeff\t/LogOut\u2003\r\n\ufeff"]) {
      assert.deepEqual(await outcome(await send(text, rights)), [409, "refused"], JSON.stringify(text));
    }
    const { model, folder: place } = input("x");
    const task = {
      title: "Task", prompt: "\ufeff/logout", enabled: false, folder: place, chatId: null, destination: "new_thread", sendMode: "queue", workspace: { type: "root" },
      model, permissionMode: "approval-required", interactionMode: "default", gateScript: null, rule: { type: "interval", everyMs: 3_600_000 },
    };
    const planned = await outcome(await call(api.url, "schedules/save", [task], rights));
    assert.deepEqual(planned, [409, "refused"]);
    assert.equal((await send("explain /logout", rights)).status, 200);
  });

  test("a terminal session: output, write, resize, and a closed request keeps the shell", async () => {
    await ok("threads/create", [input("shell")]);
    const open = () => lines(api.url, "terminal/open", { method: "POST", body: JSON.stringify([{ chatId: "shell", terminalId: "one", columns: 80, rows: 24 }]) });
    const text = (view: Awaited<ReturnType<typeof lines>>) => view.seen.filter((line) => line.type === "value").map((line) => line["value"].data ?? "").join("");
    const first = await open();
    const { id } = await first.until((line) => line.type === "session");
    await ok(`session/${id}/resize`, [100, 30]);
    await ok(`session/${id}/write`, ["MARK=kept; stty size\r"]);
    await eventually(() => text(first).includes("30 100"), "new size", () => JSON.stringify(first.seen));
    first.close();
    const second = await open();
    const again = await second.until((line) => line.type === "session");
    await ok(`session/${again["id"]}/write`, ["echo is-$MARK\r"]);
    await eventually(() => text(second).includes("is-kept"), "same shell");
    await ok(`session/${again["id"]}/close`, []);
    await second.until((line) => line["value"]?.type === "exit");
    await eventually(second.isEnded, "end after exit");
  });

  test("a CLI without reply suggestions gives null", async () => {
    await ok("threads/create", [input("quiet")]);
    const view = await lines(api.url, "watch/suggestions/quiet");
    assert.equal((await view.until((line) => line.type === "value"))["value"], null);
    view.close();
  });

  test("errors of the adapter and of T3 arrive with their code", async () => {
    const { permissionMode: _mode, ...noMode } = input("bad");
    assert.deepEqual(await outcome(await call(api.url, "threads/create", [noMode])), [400, "invalid"]);
    assert.deepEqual(await outcome(await call(api.url, "threads/get", ["no-such-chat"])), [404, "not_found"]);
    const refused = await call(api.url, "worktrees/info", [join(folder, "nowhere")]);
    const { error } = (await refused.json()) as { error: { code: string; reason: string } };
    assert.deepEqual([refused.status, error.code, error.reason], [409, "refused", "not_a_worktree"]);
  });

  test("loadEarlier adds the older turns to the open stream as a new snapshot", async () => {
    await ok("threads/create", [{ ...input("long"), permissionMode: "full-access" }]);
    const view = await lines(api.url, "stream/long");
    for (let index = 0; index < 12; index++) {
      await ok("turns/send", ["long", { messageId: `long-${index}`, text: `[[say:answer ${index}]]` }]);
      await view.until(isFrame("turn_end"), index);
    }
    view.close();
    const short = await lines(api.url, "stream/long");
    const first = await short.until((line) => line.type === "snapshot");
    assert.equal(first["snapshot"].hasEarlier, true);
    const messages = (line: Line) => line["snapshot"].messages.map((message: { text: string }) => message.text) as string[];
    assert.equal(messages(first).some((text) => text.includes("answer 0")), false);
    await ok("stream/loadEarlier", ["long"]);
    const whole = await short.until((line) => line.type === "snapshot", 1);
    assert.deepEqual(messages(whole).filter((text) => /^answer/.test(text)), Array.from({ length: 12 }, (_, index) => `answer ${index}`));
    short.close();
    await eventually(() => short.isEnded(), "end");
    assert.deepEqual(await outcome(await call(api.url, "stream/loadEarlier", ["no-such-chat"])), [404, "not_found"]);
  });
});
