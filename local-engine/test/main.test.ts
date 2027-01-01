/** The engine as the desktop app runs it: a separate process with a real T3 server and the fake CLI. */
import assert from "node:assert/strict";
import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, test } from "node:test";
import { startFakeToolServer } from "../fake/mcp-server.ts";
import { T3Connection } from "../src/connection.ts";
import { startSidecar } from "../src/index.ts";
import { ORCHESTRATION, WS_METHODS } from "../src/t3.ts";
import { adapterDir, FAKE_ACCOUNT, makeBaseDir, sidecarOptions } from "./harness.ts";

const token = "k".repeat(43);
const main = join(adapterDir, "src/main.ts");
const running = new Set<ChildProcess>();
afterEach(() => { for (const child of running) child.kill("SIGKILL"); });

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
const alive = (pid: number) => { try { process.kill(pid, 0); return true; } catch { return false; } };
const t3Of = (enginePid: number) => Number(execFileSync("/usr/bin/pgrep", ["-P", String(enginePid)], { encoding: "utf8" }).trim());

async function until(check: () => boolean | Promise<boolean>, what: string, ms = 30_000): Promise<void> {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    if (await check()) return;
    await sleep(100);
  }
  assert.fail(what);
}

function engine(baseDir: string, line = JSON.stringify({ token, t3: sidecarOptions(baseDir) }), extra: Record<string, string> = {}) {
  const child = spawn(process.execPath, [main], { stdio: ["pipe", "pipe", "pipe"], env: { PATH: process.env["PATH"], TMPDIR: process.env["TMPDIR"], ...extra } });
  running.add(child);
  const output = { stdout: "", stderr: "" };
  child.stdout.on("data", (chunk) => (output.stdout += chunk));
  child.stderr.on("data", (chunk) => (output.stderr += chunk));
  child.stdin.on("error", () => {});
  child.stdin.write(`${line}\n`);
  const exited = new Promise<number | null>((resolve) => child.once("exit", (code) => { running.delete(child); resolve(code); }));
  const ready = async () => {
    await until(() => output.stdout.includes("\n") || child.exitCode !== null, `ready line. ${output.stderr}`, 60_000);
    return (JSON.parse(output.stdout) as { event: string; port: number }).port;
  };
  return { child, output, exited, ready, pid: child.pid! };
}

async function post(port: number, path: string, args: unknown[]): Promise<{ status: number; body: any }> {
  const response = await fetch(`http://127.0.0.1:${port}/v1/${path}`, { method: "POST", headers: { authorization: `Bearer ${token}` }, body: JSON.stringify(args) });
  return { status: response.status, body: await response.json() };
}

/** Sends a message and waits until the stored chat holds the answer. */
async function turn(port: number, id: string, text: string): Promise<void> {
  const sent = await post(port, "turns/send", [id, { messageId: crypto.randomUUID(), text: `[[say:${text}]]` }]);
  assert.equal(sent.status, 200, JSON.stringify(sent.body));
  await until(async () => {
    const { body } = await post(port, "threads/get", [id]);
    return body.result?.messages.some((message: { role: string; text: string }) => message.role === "assistant" && message.text.includes(text));
  }, `answer ${text}`);
}

test("ready line, no secret in the process list, T3 restart after a crash, clean SIGTERM", async () => {
  const baseDir = makeBaseDir();
  const folder = join(baseDir, "project");
  mkdirSync(folder);
  const app = engine(baseDir);
  const port = await app.ready();
  assert.deepEqual(JSON.parse(app.output.stdout), { event: "ready", port });
  const t3 = t3Of(app.pid);
  // The option that also prints the environment has another form in Linux.
  assert.doesNotMatch(execFileSync("/bin/ps", [process.platform === "darwin" ? "-Eww" : "eww", "-o", "command=", "-p", `${app.pid},${t3}`], { encoding: "utf8" }), new RegExp(token));

  const created = await post(port, "threads/create", [{ id: "one", folder, title: "One", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" }]);
  assert.equal(created.status, 200, JSON.stringify(created.body));
  await turn(port, "one", "before the crash");

  process.kill(t3, "SIGKILL");
  await until(async () => (await post(port, "turns/stop", ["one"])).status === 503, "disconnected answer", 5000);
  await until(async () => (await post(port, "threads/rename", ["one", "Again"])).status === 200, "T3 again");
  await turn(port, "one", "after the crash");
  assert.match(app.output.stderr, /Next start in 500 ms/);
  assert.equal(app.output.stdout.trim().split("\n").length, 1);

  const second = t3Of(app.pid);
  assert.notEqual(second, t3);
  app.child.kill("SIGTERM");
  assert.equal(await app.exited, 0);
  assert.equal(alive(second), false);
  assert.ok(!`${app.output.stdout}${app.output.stderr}`.includes(token));
});

test("only inheritEnv gives T3 the variables of the engine, and the app's own values win", async () => {
  for (const inheritEnv of [true, undefined]) {
    const baseDir = makeBaseDir();
    const options = sidecarOptions(baseDir);
    const line = JSON.stringify({ token, t3: { ...options, env: { ...options.env, SKYNET_TEST_BOTH: "app" } }, inheritEnv });
    const app = engine(baseDir, line, { SKYNET_TEST_DISTRO: "linux", SKYNET_TEST_BOTH: "distro" });
    await app.ready();
    const seen = execFileSync("/bin/ps", [process.platform === "darwin" ? "-Eww" : "eww", "-o", "command=", "-p", String(t3Of(app.pid))], { encoding: "utf8" });
    assert.equal(seen.includes("SKYNET_TEST_DISTRO=linux"), inheritEnv === true);
    assert.match(seen, /SKYNET_TEST_BOTH=app/);
    app.child.kill("SIGTERM");
    assert.equal(await app.exited, 0);
  }
});

test("the app dies: the engine ends, also during the start, and leaves no T3 server", async () => {
  // This stand-in app starts the engine and is then killed. Only the closed pipe tells the engine.
  const baseDir = makeBaseDir();
  const script = join(baseDir, "app.mjs");
  writeFileSync(script, `
    import { spawn } from "node:child_process";
    const engine = spawn(process.execPath, [${JSON.stringify(main)}], { stdio: ["pipe", "pipe", "ignore"] });
    process.stdin.pipe(engine.stdin, { end: false });
    console.log(engine.pid);
    engine.stdout.on("data", (chunk) => process.stdout.write(chunk));
  `);
  for (const waitForReady of [true, false]) {
    const app = spawn(process.execPath, [script], { stdio: ["pipe", "pipe", "inherit"] });
    running.add(app);
    let out = "";
    app.stdout.on("data", (chunk) => (out += chunk));
    app.stdin.write(`${JSON.stringify({ token, t3: sidecarOptions(baseDir) })}\n`);
    await until(() => out.includes("\n"), "engine pid");
    const pid = Number(out.split("\n")[0]);
    if (waitForReady) await until(() => out.includes("ready"), "ready");
    let t3 = 0;
    await until(() => { try { t3 = t3Of(pid); } catch { /* Not started yet. */ } return t3 > 0; }, "T3 pid");
    app.kill("SIGKILL");
    running.delete(app);
    await until(() => !alive(pid) && !alive(t3), `engine or T3 still runs (ready: ${waitForReady})`, 20_000);
  }
});

test("a killed engine leaves no T3 server, and a new engine takes the folder", async () => {
  const baseDir = makeBaseDir();
  const first = engine(baseDir);
  await first.ready();
  const orphan = t3Of(first.pid);
  first.child.kill("SIGKILL");
  await first.exited;
  const next = engine(baseDir);
  await next.ready();
  assert.equal(alive(orphan), false);

  // While that engine lives, a third one must stop with T3's own code.
  const third = engine(baseDir);
  assert.equal(await third.exited, 78);
  assert.match(third.output.stderr, /Another T3 server already uses this base folder\. The engine stops \(code 78\)/);
  assert.equal(third.output.stdout, "");
  next.child.stdin.end();
  assert.equal(await next.exited, 0);
});

test("fatal codes 76 and 77 stop at once; bad settings give no detail", async () => {
  for (const code of [76, 77]) {
    const baseDir = makeBaseDir();
    const entry = join(baseDir, "exit.mjs");
    writeFileSync(entry, `process.exit(${code})`);
    const app = engine(baseDir, JSON.stringify({ token, t3: { ...sidecarOptions(baseDir), entry } }));
    assert.equal(await app.exited, code);
    assert.match(app.output.stderr, new RegExp(`The engine stops \\(code ${code}\\)`));
  }
  const app = engine(makeBaseDir(), `{"token":"${token}", oops`);
  assert.equal(await app.exited, 1);
  assert.match(app.output.stderr, /settings line on stdin is not valid/);
  assert.ok(!app.output.stderr.includes(token));
});

test("another exit code starts again with a growing wait, and a stop ends the wait", async () => {
  const baseDir = makeBaseDir();
  const entry = join(baseDir, "exit.mjs");
  writeFileSync(entry, "process.exit(1)");
  const app = engine(baseDir, JSON.stringify({ token, t3: { ...sidecarOptions(baseDir), entry } }));
  await until(() => app.output.stderr.includes("Next start in 2000 ms"), "growing wait");
  assert.match(app.output.stderr, /in 500 ms[^]*in 1000 ms[^]*in 2000 ms/);
  const before = Date.now();
  app.child.kill("SIGTERM");
  assert.equal(await app.exited, 0);
  assert.ok(Date.now() - before < 1000);
});

test("the engine is killed in the middle of an import: after the next start the chat asks first", async () => {
  const baseDir = realpathSync(makeBaseDir());
  const folder = join(realpathSync(makeBaseDir()), "old-project");
  mkdirSync(folder);
  const session = "019a0000-1111-7222-8333-999999999999";
  const sessions = join(baseDir, "home/.codex/sessions/2026/12/01");
  mkdirSync(sessions, { recursive: true });
  const at = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();
  writeFileSync(join(sessions, `rollout-2026-12-01T10-00-00-${session}.jsonl`), [
    { type: "session_meta", timestamp: at(10), payload: { id: session, cwd: folder, timestamp: at(10) } },
    { type: "response_item", timestamp: at(9), payload: { type: "message", role: "user", content: [{ type: "input_text", text: "old question" }] } },
    { type: "response_item", timestamp: at(8), payload: { type: "message", role: "assistant", content: [{ type: "output_text", text: "old answer" }] } },
  ].map((record) => `${JSON.stringify(record)}\n`).join(""));
  const base = sidecarOptions(baseDir);
  const options = {
    ...base,
    initialSettings: {
      ...base.initialSettings,
      providerInstances: {
        ...(base.initialSettings as { providerInstances?: object } | undefined)?.providerInstances,
        codex: { driver: "codex", enabled: true, config: { binaryPath: join(baseDir, "no-such-cli") } },
      },
    },
  };
  const line = JSON.stringify({ token, t3: options });
  const stateFile = join(baseDir, "skynet-pending-imports.json");

  const first = engine(baseDir, line);
  const port = await first.ready();
  // The project exists before, so the next step of the import is the state file.
  const created = await post(port, "threads/create", [{ id: "own", folder, title: "Own", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" }]);
  assert.equal(created.status, 200, JSON.stringify(created.body));
  const scan = await post(port, "import/scan", []);
  const entry = scan.body.result.find((candidate: { folder: string }) => candidate.folder === folder);
  assert.ok(entry, JSON.stringify(scan.body));
  const t3 = t3Of(first.pid);
  process.kill(t3, "SIGSTOP");
  post(port, "import/import", [[entry.id]]).catch(() => {});
  await until(() => existsSync(stateFile), "state file");
  first.child.kill("SIGKILL");
  await first.exited;
  process.kill(t3, "SIGKILL");
  await until(() => !alive(t3), "T3 ends");

  // T3 alone finishes the import, as it does when only the engine dies.
  const sidecar = await startSidecar(options);
  const connection = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  let stop = () => {};
  const projectId = await new Promise<string>((resolve, reject) => {
    stop = connection.subscribe(ORCHESTRATION.subscribeShell, () => ({}), (item) => {
      if (item.kind === "snapshot") resolve(item.snapshot.projects.find((project) => project.workspaceRoot === folder)!.id);
    }, reject);
  });
  stop();
  const { importedCount } = await connection.call(WS_METHODS.agentSessionsImport, { projectId: projectId as never, expectedWorkspaceRoot: folder });
  assert.equal(importedCount, 1);
  await connection.close();
  await sidecar.stop();

  const next = engine(baseDir, line);
  const again = await next.ready();
  await until(async () => {
    const { body } = await post(again, "threads/list", []);
    return body.result?.find((chat: { id: string }) => chat.id === `import:codex:${session}`)?.permissionMode === "approval-required";
  }, "approval-required after the start");
  next.child.kill("SIGTERM");
  assert.equal(await next.exited, 0);
});

test("a T3 server that does not stop is gone when the engine is gone", async () => {
  const baseDir = makeBaseDir();
  const entry = join(baseDir, "stuck.mjs");
  const pidFile = join(baseDir, "pid");
  const asked = join(baseDir, "asked");
  writeFileSync(entry, `
    import { readFileSync, writeFileSync } from "node:fs";
    import { createServer } from "node:http";
    const { port } = JSON.parse(readFileSync(3, "utf8"));
    process.on("SIGTERM", () => writeFileSync(${JSON.stringify(asked)}, ""));
    writeFileSync(${JSON.stringify(pidFile)}, String(process.pid));
    createServer((request, response) => response.writeHead(request.url.startsWith("/.well-known") ? 200 : 404).end()).listen(port, "127.0.0.1");
  `);
  const app = engine(baseDir, JSON.stringify({ token, t3: { ...sidecarOptions(baseDir), entry } }));
  try {
    // The engine cannot sign in there, so it stops the server, and then the app stops the engine.
    await until(() => existsSync(asked), "the first stop");
    app.child.kill("SIGTERM");
    assert.equal(await app.exited, 1);
    await until(() => !alive(Number(readFileSync(pidFile, "utf8"))), "the server still runs", 1000);
  } finally {
    if (existsSync(pidFile) && alive(Number(readFileSync(pidFile, "utf8")))) process.kill(Number(readFileSync(pidFile, "utf8")), "SIGKILL");
  }
});

/** Skynet's side of the relay: it gives each request to the tool server. */
async function forward(port: number, server: { readonly url: string; readonly token: string }): Promise<void> {
  const { body } = await fetch(`http://127.0.0.1:${port}/v1/toolRelay/open`, { method: "POST", headers: { authorization: `Bearer ${token}` }, body: JSON.stringify([{}]) });
  let session = "";
  const lines = async function* () {
    const decoder = new TextDecoder();
    let rest = "";
    for await (const chunk of body!) {
      const parts = (rest + decoder.decode(chunk, { stream: true })).split("\n");
      rest = parts.pop()!;
      for (const part of parts) yield JSON.parse(part);
    }
  };
  for await (const line of lines()) {
    if (line.type === "session") session = line.id;
    if (line.type !== "value") continue;
    if (line.value.type === "listening") await post(port, `session/${session}/allow`, [[createHash("sha256").update(server.token).digest("hex")]]);
    if (line.value.type !== "request") continue;
    const { id, method, path, headers, body: sent } = line.value;
    const authorization = new Map<string, string>(headers).get("authorization")!;
    const answer = await fetch(new URL(path, server.url), { method, headers: { authorization }, ...(method === "POST" ? { body: Buffer.from(sent, "base64") } : {}) });
    const data = Buffer.from(await answer.arrayBuffer()).toString("base64");
    await post(port, `session/${session}/answer`, [{ id, status: answer.status, headers: [["content-type", answer.headers.get("content-type") ?? "text/plain"]], data, end: true }]);
  }
}

/** The engine is killed during a turn, and starts again when Skynet's tools have another address. */
for (const wsl of [false, true]) {
  test(`a cut turn that T3 continues alone has Skynet's tools at their new address${wsl ? ", through the relay" : ""}`, async (t) => {
    const baseDir = makeBaseDir();
    const folder = join(baseDir, "project");
    mkdirSync(folder);
    const [before, after] = [await startFakeToolServer("old"), await startFakeToolServer("new")];
    t.after(() => Promise.all([before.stop(), after.stop()]));
    const first = engine(baseDir);
    const port = await first.ready();
    const created = await post(port, "threads/create", [{ id: "cut", folder, title: "Cut", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "full-access", toolServer: { url: before.url, token: before.token } }]);
    assert.equal(created.status, 200, JSON.stringify(created.body));
    await post(port, "turns/send", ["cut", { messageId: "cut-1", text: "[[say:half]][[sleep:25000]]" }]);
    await until(async () => (await post(port, "threads/get", ["cut"])).body.result.messages.some((message: { role: string }) => message.role === "assistant"), "the first text");
    const t3 = t3Of(first.pid);
    process.kill(first.pid, "SIGKILL");
    process.kill(t3, "SIGKILL");
    await first.exited;
    await before.stop();

    const line = { token, t3: sidecarOptions(baseDir) };
    const path = new URL(after.url).pathname;
    const second = engine(baseDir, JSON.stringify(wsl
      ? { ...line, toolRelay: { port: 0, chats: { cut: { path, token: after.token } } } }
      : { ...line, toolServers: { cut: { url: after.url, token: after.token }, unknown: { url: after.url, token: "x" } } }));
    const next = await second.ready();
    if (wsl) void forward(next, after).catch(() => {});
    const read = async () => JSON.stringify((await post(next, "threads/get", ["cut"])).body);
    await until(async () => (await read()).includes("owner=new"), "the tools of the continued turn", 60_000).catch(async (error) => assert.fail(`${error.message}: ${(await read()).slice(-800)}`));
    const saved = JSON.parse(readFileSync(join(baseDir, "userdata", "settings.json"), "utf8"));
    assert.equal(Object.keys(saved.mcpServers).length, 1, "a chat that T3 does not have gets no server");
    second.child.kill("SIGTERM");
    assert.equal(await second.exited, 0);
    assert.ok(!`${second.output.stdout}${second.output.stderr}`.includes(after.token));
  });
}
