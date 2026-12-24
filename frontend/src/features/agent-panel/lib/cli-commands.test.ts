import assert from "node:assert/strict";
import test from "node:test";
import type { SlashCommand } from "@/shared/ui/agent/slash-commands";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { CLI_COMMAND_TABLES, CLI_CONTROLS } from "./cli-command-tables.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { cliCommands, type CliCommandRow } from "./cli-commands.ts";

const own: SlashCommand[] = [
  "compact model thinking new resume name login logout copy export settings chat hotkeys fork".split(
    " ",
  ),
]
  .flat()
  .map((name) => ({ name, description: `own ${name}` }));
const texts = {
  described: { compact: "Compact" },
  screens: { fast: "Model", usage: "Usage", mcp: "MCP" },
  instead: { permissions: "menu", attach: "type @", rewind: "edit" },
  terminalOnly: (command: string) => `terminal ${command}`,
};
const row = (name: string, aliases: string[] = []): CliCommandRow => ({
  name,
  description: "",
  hint: "",
  aliases,
});
const merge = (provider: string, rows: CliCommandRow[] = []) =>
  cliCommands(own, provider, "CLI", rows, texts);
const byName = (commands: SlashCommand[], name: string) =>
  commands.filter((c) => c.name === name || c.aliases?.includes(name));

void test("each mapped command has a control, and no table names a command twice", () => {
  for (const [provider, table] of Object.entries(CLI_COMMAND_TABLES)) {
    const groups = table.mapped.split(" ").filter(Boolean);
    for (const group of groups)
      assert.ok(Object.hasOwn(CLI_CONTROLS, group.split("/")[0]!), `${provider} ${group}`);
    const names = `${table.mapped} ${table.terminal}`.split(/[ /]/).filter(Boolean);
    assert.deepEqual(names, [...new Set(names)], provider);
  }
});

void test("a CLI's own name for a command runs this app's control", () => {
  const commands = merge("claude-code");
  const [clear] = byName(commands, "clear");
  assert.deepEqual([clear!.as, clear!.cli, clear!.description], ["new", "CLI", "own new"]);
  assert.deepEqual(
    [byName(commands, "continue")[0]!.as, byName(commands, "stats")[0]!.as],
    ["resume", "usage"],
  );
  assert.deepEqual(
    byName(commands, "new").map((c) => c.cli),
    [undefined],
  );
});

void test("a command of the terminal is not in the menu but has its notice under each name", () => {
  const [found] = byName(merge("codex-cli"), "clean");
  assert.deepEqual([found!.name, found!.hidden, found!.notice], ["stop", true, "terminal stop"]);
});

void test("the list of the CLI wins over the table", () => {
  const [found, ...more] = byName(merge("claude-code", [row("voice")]), "voice");
  assert.deepEqual([found!.send, found!.notice, more], [true, undefined, []]);
});

void test("a command with the name of this app's own is a second row", () => {
  const rows = byName(merge("claude-code", [row("fork"), row("compact")]), "fork");
  assert.deepEqual(
    rows.map((c) => [c.cli, c.send]),
    [
      [undefined, undefined],
      ["CLI", true],
    ],
  );
});

void test("the settings of the chat stay with this app, also when the CLI lists them", () => {
  const listed = ["model", "clear", "effort", "permissions", "resume"].map((name) => row(name));
  assert.deepEqual(
    merge("antigravity", listed).filter((c) => c.send),
    [],
  );
});

void test("a new command of a newer CLI needs no table row, and an unknown CLI needs no table", () => {
  assert.equal(byName(merge("kiro", [row("brand-new", ["bn"])]), "bn")[0]!.send, true);
  const custom = merge("acp:some-agent", [row("plan")]);
  assert.deepEqual(
    custom.slice(own.length).map((c) => c.name),
    ["plan"],
  );
  assert.equal(merge("constructor").length, own.length);
});

void test("fx has a fixed list, because it gives none", () => {
  const sent = merge("fx").filter((c) => c.send);
  assert.deepEqual(
    sent.map((c) => [c.name, c.description]),
    [
      ["compact", "Compact"],
      ["rename", ""],
    ],
  );
});
