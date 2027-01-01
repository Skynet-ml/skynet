import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { startFakeAccounts, type FakeAccounts } from "../fake/providers-setup.ts";
import { T3Connection } from "../src/connection.ts";
import type { Context } from "../src/context.ts";
import { createMcp, serverName } from "../src/mcp.ts";
import { Shell } from "../src/shell.ts";
import { startSidecar } from "../src/sidecar.ts";
import { LocalChatError } from "../src/types.ts";
import { makeBaseDir, sidecarOptions } from "./harness.ts";

const target = { chatId: "chat", providerThreadId: "session", server: "notes" };
const refused = (t3Tag: string) => new LocalChatError("refused", "No.", { t3Tag });

/** T3 without a CLI: each answer is a value, or an error to throw. */
function mcpWith(answers: Readonly<Record<string, unknown>>) {
  const calls: Array<readonly [string, unknown]> = [];
  const connection = {
    call: async (method: string, input: unknown) => {
      calls.push([method, input]);
      const answer = answers[method];
      if (answer instanceof Error) throw answer;
      return answer;
    },
  };
  const shell = {
    ready: async () => {},
    folderPath: (project: string) => (project === "p1" ? "/work/app" : ""),
    projectIdForFolder: (folder: string) => (folder === "/work/app" ? "p1" : undefined),
  };
  return { mcp: createMcp({ connection, shell } as unknown as Context), calls };
}

test("failures are those of the CLIs' own servers, never Skynet's", async () => {
  const { mcp } = mcpWith({
    "server.getConfig": {
      providers: [
        { instanceId: "claudeAgent_2", driver: "claudeAgent", mcpStartupFailures: [
          { name: "notes", canDisable: true, definedBy: "agent", projectId: null, signIn: { threadId: "chat", providerThreadId: "session" } },
          { name: serverName("chat"), canDisable: true, definedBy: "settings", projectId: null },
        ] },
        { instanceId: "codex", driver: "codex", mcpStartupFailures: [{ name: "files", canDisable: false, definedBy: "project", projectId: "p" }] },
        { instanceId: "pi", driver: "pi" },
      ],
    },
  });
  assert.deepEqual(await mcp.failures(), [
    { account: "claudeAgent_2", driver: "claudeAgent", server: "notes", signIn: target },
    { account: "codex", driver: "codex", server: "files", signIn: null },
  ]);
});

test("the tools Codex may always use are listed by name and folder, and go back by their full identity", async () => {
  const approval = { projectId: "p1", instanceId: "codex", server: "t3-code", tool: "browser_open" };
  const { mcp, calls } = mcpWith({
    "server.getConfig": {
      settings: { codexMcpToolApprovals: [approval, { ...approval, projectId: "gone", instanceId: "old" }] },
      providers: [{ instanceId: "codex", driver: "codex", displayName: "Work" }],
    },
  });
  const [first, second] = await mcp.approvals();
  assert.deepEqual(first, { project: "p1", account: "codex", server: "t3-code", tool: "browser_open", folder: "/work/app", accountName: "Work" });
  assert.deepEqual([second?.folder, second?.accountName], ["", null]);
  await mcp.revokeApprovals([first!]);
  assert.deepEqual(calls.find(([method]) => method === "server.updateSettings"), ["server.updateSettings", { patch: { revokeCodexMcpToolApprovals: [approval] } }]);
});

test("a sign-in gives the page to open, or null when there is nothing left to do", async () => {
  const { mcp, calls } = mcpWith({ "provider.mcpSignIn.start": { authorizationUrl: "https://notes.example/authorize", signedInAt: null } });
  assert.deepEqual(await mcp.signIn(target), { url: "https://notes.example/authorize" });
  assert.deepEqual(calls, [["provider.mcpSignIn.start", { threadId: "chat", providerThreadId: "session", server: "notes" }]]);
  const done = mcpWith({ "provider.mcpSignIn.start": { authorizationUrl: null, signedInAt: "2026-01-01T00:00:00.000Z" } });
  assert.deepEqual(await done.mcp.signIn(target), { url: null });
});

test("a sign-in is finished when T3 says so, and a lost connection is not an answer", async () => {
  const method = "provider.mcpSignIn.complete";
  assert.equal(await mcpWith({ [method]: { signedInAt: "2026-01-01T00:00:00.000Z" } }).mcp.signInFinished(target), true);
  assert.equal(await mcpWith({ [method]: refused("ProviderMcpSignInError") }).mcp.signInFinished(target), false);
  await assert.rejects(mcpWith({ [method]: new LocalChatError("disconnected", "Lost.") }).mcp.signInFinished(target), { code: "disconnected" });
});

let fake: FakeAccounts;
before(async () => void (fake = await startFakeAccounts()));
after(() => fake?.stop());

test("the real server accepts the three calls", async () => {
  assert.deepEqual(await fake.chat.mcp.failures(), []);
  // No session is open, so T3 cannot sign in. It must refuse the target, not the form of the request.
  await assert.rejects(fake.chat.mcp.signIn(target), { code: "refused", t3Tag: "ProviderMcpSignInError" });
  assert.equal(await fake.chat.mcp.signInFinished(target), false);
});

const http = { type: "http", url: "https://notes.example/mcp", headers: [{ name: "Authorization", value: "", sensitive: true, valueRedacted: true }] };
const engine = {
  mcpServers: { notes: { enabled: true, transport: http }, [serverName("chat")]: { enabled: false, transport: http } },
  projectSettingsOverrides: { p1: { mcpServers: { files: { enabled: false, transport: http } } }, gone: { mcpServers: { old: { enabled: true, transport: http } } }, p2: { mcpServers: { notes: { enabled: false } } } },
  disabledAgentMcpServers: ["slack"],
};

test("the engine's own servers are listed for all folders and for one, without Skynet's", async () => {
  const { mcp, calls } = mcpWith({
    "server.getSettings": engine,
    "mcpGateway.servers": { enabled: true, servers: [
      { name: "notes", summary: "https://notes.example/mcp", signIn: "signed-out", icon: "data:image/png;base64,AAAA" },
      { name: "files", summary: "files-server", signIn: "signed-out", unavailable: "turned-off", icon: "https://files.example/icon.png" },
      { name: serverName("chat"), summary: "http://127.0.0.1", signIn: "no-sign-in" },
    ] },
  });
  assert.deepEqual(await mcp.servers(), [
    { name: "notes", folder: null, address: "https://notes.example/mcp", on: true, signIn: "signed_out", canSignIn: true, icon: "data:image/png;base64,AAAA" },
    { name: "files", folder: "/work/app", address: "files-server", on: false, signIn: "signed_out", canSignIn: false },
  ]);
  assert.deepEqual(calls.filter(([method]) => method === "mcpGateway.servers").map(([, input]) => input), [{}, { projectId: "p1" }]);
});

test("a switch of an engine server keeps the rest of its settings", async () => {
  const { mcp, calls } = mcpWith({ "server.getSettings": engine, "mcpGateway.servers": { enabled: true, servers: [] } });
  await mcp.setServer({ name: "notes", folder: null, on: false });
  await mcp.setServer({ name: "files", folder: "/work/app", on: true });
  assert.deepEqual(calls.filter(([method]) => method === "server.updateSettings").map(([, input]) => input), [
    { patch: { mcpServers: { notes: { enabled: false, transport: http } } } },
    { patch: { setProjectMcpServer: { projectId: "p1", name: "files", server: { enabled: true, transport: http } } } },
  ]);
  await assert.rejects(mcp.setServer({ name: "none", folder: null, on: true }), { code: "not_found" });
  await assert.rejects(mcp.setServer({ name: "files", folder: "/other", on: true }), { code: "not_found" });
  await assert.rejects(mcp.setServer({ name: serverName("chat"), folder: null, on: true }), { code: "invalid" });
});

test("an engine server is signed out before it is removed, and a failed sign-out keeps it", async () => {
  const stdio = { type: "stdio", command: "files-server", args: [], env: [] };
  const answers = {
    "server.getSettings": { ...engine, projectSettingsOverrides: { p1: { mcpServers: { files: { enabled: true, transport: stdio }, docs: { enabled: true, transport: http } } } } },
    "mcpGateway.servers": { enabled: true, servers: [] },
  };
  const changes = (calls: ReadonlyArray<readonly [string, unknown]>) => calls.filter(([method]) => method === "server.updateSettings" || method === "mcpGateway.signOut");
  const { mcp, calls } = mcpWith(answers);
  await mcp.removeServer({ name: "notes", folder: null });
  await mcp.removeServer({ name: "docs", folder: "/work/app" });
  await mcp.removeServer({ name: "files", folder: "/work/app" });
  assert.deepEqual(changes(calls), [
    ["mcpGateway.signOut", { server: "notes", removingFrom: null }],
    ["server.updateSettings", { patch: { mcpServers: { notes: null } } }],
    ["mcpGateway.signOut", { server: "docs", removingFrom: "p1" }],
    ["server.updateSettings", { patch: { removeProjectMcpServer: { projectId: "p1", name: "docs" } } }],
    ["server.updateSettings", { patch: { removeProjectMcpServer: { projectId: "p1", name: "files" } } }],
  ]);
  const failing = mcpWith({ ...answers, "mcpGateway.signOut": refused("McpGatewayError") });
  await assert.rejects(failing.mcp.removeServer({ name: "notes", folder: null }), { code: "refused" });
  assert.deepEqual(changes(failing.calls).map(([method]) => method), ["mcpGateway.signOut"]);
  await assert.rejects(mcp.removeServer({ name: "none", folder: null }), { code: "not_found" });
  await assert.rejects(mcp.removeServer({ name: serverName("chat"), folder: null }), { code: "invalid" });
});

test("the sign-in of an engine server ends with the address of the browser", async () => {
  const { mcp, calls } = mcpWith({ "mcpGateway.signIn.start": { authorizationUrl: "https://notes.example/authorize" }, "mcpGateway.signIn.complete": { signedInAt: "x" } });
  assert.deepEqual(await mcp.startServerSignIn({ name: "notes", folder: null }), { url: "https://notes.example/authorize" });
  await mcp.finishServerSignIn({ name: "files", folder: "/work/app", callbackUrl: " http://127.0.0.1:1/callback?code=c " });
  await mcp.signOutServer({ name: "notes", folder: null });
  assert.deepEqual(calls, [
    ["mcpGateway.signIn.start", { server: "notes" }],
    ["mcpGateway.signIn.complete", { server: "files", projectId: "p1", callbackUrl: "http://127.0.0.1:1/callback?code=c" }],
    ["mcpGateway.signOut", { server: "notes" }],
  ]);
});

test("the agents skip a server of a CLI's own file, unless a rule keeps it", async () => {
  const { mcp, calls } = mcpWith({ "server.getSettings": engine });
  assert.deepEqual(await mcp.agentServersOff(), ["slack"]);
  assert.deepEqual(await mcp.setAgentServer("slack", false), ["slack"]);
  assert.deepEqual(calls.find(([method]) => method === "server.updateSettings")?.[1], { patch: { setAgentMcpServerOff: { name: "slack", off: true } } });
  await assert.rejects(mcp.setAgentServer("slack", true), { code: "refused" });
  await assert.rejects(mcp.setAgentServer("a\nb", true), { code: "invalid" });
});

test("a failed sign-in can be silenced, and only a CLI's own server can be turned off", async () => {
  const current = { ...engine, dismissedMcpSignIns: ["files"] };
  const { mcp, calls } = mcpWith({ "server.getSettings": current });
  const choices = await Promise.all(["slack", "github", "git.hub", "notes", "files"].map((name) => mcp.signInChoice(name)));
  assert.deepEqual(choices, ["off", "turn_off", "dismiss", "dismiss", "dismissed"]);
  await mcp.dismissSignIn("files");
  assert.equal(calls.some(([method]) => method === "server.updateSettings"), false);
  await assert.rejects(mcp.dismissSignIn("notes"), { code: "refused" });
  assert.deepEqual(calls.find(([method]) => method === "server.updateSettings")?.[1], { patch: { dismissedMcpSignIns: ["files", "notes"] } });
  await assert.rejects(mcp.dismissSignIn("a\nb"), { code: "invalid" });
});

test("T3 keeps a silenced sign-in", async () => {
  const sidecar = await startSidecar(sidecarOptions(makeBaseDir()));
  const connection = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  const shell = new Shell(connection);
  try {
    const mcp = createMcp({ connection, shell });
    assert.equal(await mcp.signInChoice("git.hub"), "dismiss");
    await mcp.dismissSignIn("git.hub");
    assert.equal(await mcp.signInChoice("git.hub"), "dismissed");
  } finally {
    shell.close();
    await connection.close();
    await sidecar.stop();
  }
});

const command = { type: "stdio", command: "npx", args: ["files server"], env: [{ name: "TOKEN", value: "", sensitive: true, valueRedacted: true }, { name: "MODE", value: "fast", sensitive: false }] };
const setups = (over: object = {}) => ({
  "server.getConfig": { settings: { eagerMcpServers: ["runner"], ...engine, mcpServers: { ...engine.mcpServers, runner: { enabled: false, transport: command } } }, ...over },
  "server.getSettings": engine,
  "mcpGateway.servers": { enabled: true, servers: [] },
});
test("the pictures of the servers are given by name, and only as data", async () => {
  const { mcp, calls } = mcpWith({ "mcpGateway.serverIcons": { icons: { Notes: "data:image/png;base64,AAAA", odd: "https://files.example/icon.png" } } });
  assert.deepEqual(await mcp.serverIcons(), { Notes: "data:image/png;base64,AAAA" });
  assert.deepEqual(calls, [["mcpGateway.serverIcons", {}]]);
});

const writes = (calls: ReadonlyArray<readonly [string, unknown]>) => calls.filter(([method]) => method === "server.updateSettings" || method === "mcpGateway.signOut");
const blank = { kind: "command", command: "", args: [], address: "", values: [], client: null } as const;

test("the setup of a server opens without its secrets", async () => {
  const { mcp } = mcpWith(setups());
  assert.deepEqual(await mcp.serverSetup({ name: "runner", folder: null }), {
    kind: "command", command: "npx", args: ["files server"], address: "", client: null,
    values: [{ name: "TOKEN", value: "", secret: true, savedAs: "TOKEN" }, { name: "MODE", value: "fast", secret: false }],
    startsWithChat: true, canSetStart: true,
  });
  const files = await mcp.serverSetup({ name: "files", folder: "/work/app" });
  assert.deepEqual([files.kind, files.address, files.startsWithChat], ["address", "https://notes.example/mcp", false]);
  await assert.rejects(mcp.serverSetup({ name: "none", folder: null }), { code: "not_found" });
  await assert.rejects(mcp.serverSetup({ name: serverName("chat"), folder: null }), { code: "invalid" });
  const locked = mcpWith(setups({ managedPolicy: { organization: "Acme", lockedSettings: ["eagerMcpServers"] } }));
  assert.equal((await locked.mcp.serverSetup({ name: "runner", folder: null })).canSetStart, false);
});

test("a new server is saved for every folder, and a wrong one says which field", async () => {
  const { mcp, calls } = mcpWith(setups());
  await mcp.saveServer({ name: "docs", folder: null, isNew: true, setup: { ...blank, command: " npx ", args: ["-y", "", "docs"], values: [{ name: "KEY", value: "v", secret: true }], startsWithChat: true } });
  await mcp.saveServer({
    name: "web", folder: null, isNew: true, on: false,
    setup: { ...blank, kind: "address", address: "https://web.example/mcp", client: { id: "app", secret: "s", secretSaved: false, issuer: "", tokenAddress: "" } },
  });
  assert.deepEqual(writes(calls), [
    ["server.updateSettings", { patch: { mcpServers: { docs: { enabled: true, transport: { type: "stdio", command: "npx", args: ["-y", "docs"], env: [{ name: "KEY", value: "v", sensitive: true }] } } }, setMcpServerEager: { name: "docs", eager: true } } }],
    ["server.updateSettings", { patch: { mcpServers: { web: { enabled: false, transport: { type: "http", url: "https://web.example/mcp", headers: [], oauth: { clientId: "app", clientSecret: { value: "s", sensitive: true } } } } } } }],
  ]);
  const wrong = async (change: object, reason: string, name = "docs") => {
    await assert.rejects(mcp.saveServer({ name, folder: null, isNew: true, setup: { ...blank, command: "npx", ...change } }), { code: "invalid", reason });
  };
  await wrong({}, "name:invalid", "My docs");
  await wrong({}, "name:invalid", serverName("other"));
  await wrong({}, "name:taken", "notes");
  await wrong({ command: " " }, "command:missing");
  await wrong({ kind: "address", address: "ftp://x" }, "url:invalid");
  await wrong({ values: [{ name: "A", value: "1", secret: false }, { name: "A", value: "2", secret: false }] }, "variable:duplicate:1");
  await wrong({ values: [{ name: "A", value: "", secret: true }] }, "variable:value:0");
  assert.equal(writes(calls).length, 2);
});

test("an edit keeps the hidden secrets and the switch, and signs out first when the address changes", async () => {
  const { mcp, calls } = mcpWith(setups());
  const { canSetStart: _, startsWithChat: __, ...runner } = await mcp.serverSetup({ name: "runner", folder: null });
  await mcp.saveServer({ name: "runner", folder: null, isNew: false, setup: { ...runner, values: [{ ...runner.values[0]!, name: "KEY" }] } });
  const { canSetStart: ___, startsWithChat: ____, ...files } = await mcp.serverSetup({ name: "files", folder: "/work/app" });
  await mcp.saveServer({ name: "files", folder: "/work/app", isNew: false, setup: { ...files, address: "https://new.example/mcp" } });
  const authorization = { name: "Authorization", value: "", sensitive: true, valueRedacted: true };
  assert.deepEqual(writes(calls), [
    ["server.updateSettings", { patch: { mcpServers: { runner: { enabled: false, transport: { ...command, env: [{ name: "KEY", value: "", sensitive: true, valueRedacted: true, storedAs: { server: "runner", variable: "TOKEN" } }] } } } } }],
    ["mcpGateway.signOut", { server: "files", removingFrom: "p1" }],
    ["server.updateSettings", { patch: { setProjectMcpServer: { projectId: "p1", name: "files", server: { enabled: false, transport: { type: "http", url: "https://new.example/mcp", headers: [authorization] } } } } }],
  ]);
  await assert.rejects(mcp.saveServer({ name: "none", folder: null, isNew: false, setup: files }), { code: "not_found" });
  const failing = mcpWith({ ...setups(), "mcpGateway.signOut": refused("McpGatewayError") });
  await assert.rejects(failing.mcp.saveServer({ name: "files", folder: "/work/app", isNew: false, setup: { ...files, address: "https://new.example/mcp" } }), { code: "refused" });
  assert.deepEqual(writes(failing.calls).map(([method]) => method), ["mcpGateway.signOut"]);
});

test("the servers of the CLIs' own files are offered under a free name, and nothing is written", async () => {
  const source = { agent: "Claude", driver: "claudeAgent", file: "~/.claude.json" };
  const { mcp, calls } = mcpWith({
    ...setups(),
    "tools.agentMcpServers": { servers: [
      { name: "Notes", transport: { ...http, headers: [{ name: "Authorization", value: "", sensitive: true }] }, valuesToEnter: ["Authorization header"], dropped: [], sources: [source] },
      { name: "notes", transport: { type: "stdio", command: "other", args: [], env: [{ name: "KEY", value: "", sensitive: true }] }, valuesToEnter: ["KEY"], dropped: ["timeout"], sources: [{ ...source, project: "/work/app", disabled: true }], icon: "data:image/png;base64,x" },
      { name: "old", unsupported: "sse", valuesToEnter: [], dropped: [], sources: [source] },
    ] },
  });
  assert.deepEqual(await mcp.foundServers(), [
    { name: "Notes", newName: "notes-2", state: "added", on: true, dropped: [], sources: [{ cli: "Claude", file: "~/.claude.json", folder: null }], setup: { ...blank, kind: "address", address: "https://notes.example/mcp", values: [{ name: "Authorization", value: "", secret: true }] } },
    { name: "notes", newName: "notes-2", state: "new", on: false, dropped: ["timeout"], sources: [{ cli: "Claude", file: "~/.claude.json", folder: "/work/app" }], setup: { ...blank, command: "other", values: [{ name: "KEY", value: "", secret: true }] } },
    { name: "old", newName: "old", state: "unsupported", on: true, dropped: [], sources: [{ cli: "Claude", file: "~/.claude.json", folder: null }], setup: null },
  ]);
  assert.deepEqual(writes(calls), []);
});

test("one folder switches a general server on or off, or follows the general switch again", async () => {
  const own = { ...engine, projectSettingsOverrides: { p1: { mcpServers: { ...engine.projectSettingsOverrides.p1.mcpServers, notes: { enabled: false } } } } };
  const { mcp, calls } = mcpWith({
    "server.getSettings": own,
    "mcpGateway.servers": { enabled: true, servers: [{ name: "notes", summary: "https://notes.example/mcp", signIn: "no-sign-in" }] },
  });
  assert.deepEqual((await mcp.servers()).find(({ folder }) => folder === null)?.folders, [{ folder: "/work/app", on: false }]);
  await mcp.setServerInFolder({ name: "notes", folder: "/work/app", on: true });
  await mcp.setServerInFolder({ name: "notes", folder: "/work/app", on: null });
  assert.deepEqual(writes(calls), [
    ["server.updateSettings", { patch: { setProjectMcpServer: { projectId: "p1", name: "notes", server: { enabled: true } } } }],
    ["server.updateSettings", { patch: { removeProjectMcpServer: { projectId: "p1", name: "notes" } } }],
  ]);
  // The folder's own server is not an override, and an unknown one has nothing to switch.
  await assert.rejects(mcp.setServerInFolder({ name: "files", folder: "/work/app", on: null }), { code: "not_found" });
  await assert.rejects(mcp.setServerInFolder({ name: serverName("chat"), folder: "/work/app", on: true }), { code: "invalid" });
});
