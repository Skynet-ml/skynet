/** The slash commands of a CLI account: T3's own list, and the commands that T3 keeps from the CLI. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { startTurnsChat } from "../fake/turns-chat.ts";
import type { Context } from "../src/context.ts";
import { createSlashCommands } from "../src/slash-commands.ts";
import { WS_METHODS } from "../src/t3.ts";

const command = (name: string, hint?: string) => ({ name, description: `Run ${name}`, ...(hint ? { input: { hint } } : {}) });

test("a folder's list replaces the account's list; doubles, clear and fork are left out", async () => {
  const scans: unknown[] = [];
  const commands = createSlashCommands({
    connection: {
      call: async (method: string, input: { cwd?: string }) => {
        const provider = { instanceId: "codex", slashCommands: [command("review"), command("clear"), { name: "init" }, command("fork"), command("review", "twice")] };
        if (method === WS_METHODS.serverGetConfig) return { providers: [provider] };
        scans.push(input);
        return { providers: [{ ...provider, workspaceSnapshots: input.cwd === "/repo" ? [{ cwd: "/repo", slashCommands: [command("deploy", "<place>")], slashCommandsPending: true }] : [] }] };
      },
    },
  } as unknown as Context);
  const own = { commands: [{ name: "review", description: "Run review", hint: "" }, { name: "init", description: "", hint: "" }], more: false };
  assert.deepEqual(await commands.list("codex"), own);
  assert.deepEqual(scans, []);
  assert.deepEqual(await commands.list("codex", "/repo"), { commands: [{ name: "deploy", description: "Run deploy", hint: "<place>" }], more: true });
  assert.deepEqual(await commands.list("codex", "/gone"), own);
  assert.deepEqual(scans[0], { instanceId: "codex", cwd: "/repo", workspaceSnapshotsOnDemand: true });
  await assert.rejects(commands.list("nobody"), { code: "not_found" });
});

let run: Awaited<ReturnType<typeof startTurnsChat>>;
before(async () => { run = await startTurnsChat(); });
after(() => run?.close());

test("a real server answers with and without a folder", async () => {
  for (const folder of [undefined, process.cwd()]) {
    const { commands, more } = await run.chat.slashCommands.list("turns_a", folder);
    assert.ok(Array.isArray(commands));
    assert.equal(typeof more, "boolean");
  }
});
