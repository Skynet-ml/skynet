import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { startFakeAccounts, type FakeAccounts } from "../fake/providers-setup.ts";
import type { Context } from "../src/context.ts";
import { createMcp, serverName } from "../src/mcp.ts";
import { LocalChatError } from "../src/types.ts";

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
  return { mcp: createMcp({ connection } as unknown as Context), calls };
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
