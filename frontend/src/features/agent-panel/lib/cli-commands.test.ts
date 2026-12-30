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
  screens: {
    fast: "Model",
    usage: "Usage",
    mcp: "MCP",
    plan: "Plan",
    changes: "Changes",
    background: "Background tasks",
    terminal: "Terminal",
    theme: "Theme",
    sound: "Sound",
    providers: "Providers",
    voice: "Voice",
    folder: "Folder",
    hooks: "Hooks",
    stop_terminals: "Stop terminals",
    delete: "Delete",
  },
  instead: { permissions: "menu", attach: "type @", rewind: "edit" },
  terminalOnly: (command: string) => `terminal ${command}`,
  noControl: (command: string) => `no control ${command}`,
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
    for (const name of Object.keys(table.controls ?? {}))
      assert.ok(
        groups.some((group) => group.split("/")[0] === name),
        `${provider} ${name}`,
      );
    const names = `${table.mapped} ${table.terminal} ${table.noControl ?? ""}`
      .split(/[ /]/)
      .filter(Boolean);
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
  const [found] = byName(merge("codex-cli"), "quit");
  assert.deepEqual([found!.name, found!.hidden, found!.notice], ["exit", true, "terminal exit"]);
});

// The names that the CLI's protocol can run, or that this app has a screen for.
// `null` is a name with no control here, so its notice must not say "only in the terminal".
// The list is by hand: the vendor command lists it comes from are not in this repository.
const CONTROLS: Record<string, Record<string, string | null>> = {
  "claude-code": {
    diff: "changes",
    theme: "theme",
    voice: "voice",
    stop: "background",
    workflows: "background",
    tasks: "background",
    bashes: "background",
    keybindings: "hotkeys",
    update: "providers",
    plan: "plan",
  },
  "codex-cli": {
    plan: "plan",
    ps: "background",
    stop: "stop_terminals",
    clean: "stop_terminals",
    hooks: "hooks",
    delete: "delete",
    pwd: "folder",
    cwd: "folder",
    diff: "changes",
    theme: "theme",
    voice: "voice",
    agents: "background",
    keymap: "hotkeys",
    archive: null,
    approve: null,
    apps: null,
    "debug-config": null,
    experimental: null,
    feedback: null,
    import: null,
    memories: null,
    plugins: null,
    rc: null,
    remote: null,
  },
  opencode: {
    diff: "changes",
    themes: "theme",
    update: "providers",
    terminal: "terminal",
    agents: null,
    redo: null,
  },
  fx: {
    agents: "background",
    theme: "theme",
    sound: "sound",
    undo: null,
    version: null,
    workspace: null,
  },
  kiro: { load: "resume", save: "export", theme: "theme", voice: "voice", plan: "plan", "session-id": null },
  copilot: {
    diff: "changes",
    theme: "theme",
    voice: "voice",
    tasks: "background",
    workflows: "background",
    update: "providers",
    upgrade: "providers",
    user: "providers",
    plan: "plan",
  },
  antigravity: {
    diff: "changes",
    theme: "theme",
    voice: "voice",
    record: "voice",
    agents: "background",
    tasks: "background",
    keybindings: "hotkeys",
    plan: "plan",
  },
  muse: {
    theme: "theme",
    voice: "voice",
    subagents: "background",
    tasks: "background",
    ts: "background",
    ps: "background",
    keymap: "hotkeys",
  },
};

void test("a name with a control or a protocol method never says that only the terminal has it", () => {
  for (const [provider, names] of Object.entries(CONTROLS))
    for (const [name, control] of Object.entries(names)) {
      const [found, ...more] = byName(merge(provider), name);
      assert.ok(found, `${provider} /${name}`);
      assert.equal(more.length, 0, `${provider} /${name}`);
      assert.deepEqual(
        [found.as, found.notice],
        control ? [control, undefined] : [undefined, `no control ${found.name}`],
        `${provider} /${name}`,
      );
    }
});

void test("a name that means something else, or nothing here, is not an update", () => {
  for (const provider of ["claude-code", "muse"])
    assert.equal(byName(merge(provider), "upgrade")[0]!.notice, "terminal upgrade");
});

void test("this app's own command takes any text when the CLI has a command of that name", () => {
  const claimed = (commands: SlashCommand[], name: string) =>
    !!commands.find((c) => c.name === name && !c.cli)!.claimed;
  assert.equal(claimed(merge("claude-code"), "new"), true);
  assert.equal(claimed(merge("claude-code"), "copy"), true);
  assert.equal(claimed(merge("claude-code"), "hotkeys"), false);
  assert.equal(claimed(merge("acp:some-agent"), "new"), true);
});

void test("the text after /plan is a message in plan mode", () => {
  const [plan] = byName(merge("codex-cli", [row("plan")]), "plan");
  assert.deepEqual(
    [plan!.as, plan!.prefix, plan!.argHint, plan!.send],
    ["plan", true, "<message>", undefined],
  );
});

void test("the list of the CLI wins over the table", () => {
  const [found, ...more] = byName(merge("claude-code", [row("theme")]), "theme");
  assert.deepEqual([found!.send, found!.notice, more], [true, undefined, []]);
});

void test("a listed command wins over this app's command of the same name", () => {
  for (const provider of ["claude-code", "acp:some-agent"]) {
    const commands = merge(provider, [row("compact"), row("copy")]);
    for (const name of ["compact", "copy"])
      assert.deepEqual(
        byName(commands, name).map((c) => [c.cli, c.send]),
        [["CLI", true]],
        `${provider} /${name}`,
      );
  }
});

void test("a CLI's name for a command wins over an alias of this app's command", () => {
  const settings = { name: "settings", aliases: ["prefs", "options"], description: "" };
  const commands = cliCommands([settings], "acp:some-agent", "CLI", [row("prefs")], texts);
  assert.deepEqual(
    commands.map((c) => [c.name, c.aliases, c.send]),
    [
      ["settings", ["options"], undefined],
      ["prefs", [], true],
    ],
  );
});

void test("a chat with a CLI never has this app's own compact", () => {
  for (const provider of [...Object.keys(CLI_COMMAND_TABLES), "acp:some-agent"])
    for (const rows of [[], [row("compact")]])
      assert.deepEqual(
        merge(provider, rows).filter((c) => c.name === "compact" && !c.send),
        [],
        provider,
      );
});

void test("the settings of the chat stay with this app, also when the CLI lists them", () => {
  const listed = ["model", "clear", "effort", "permissions", "resume"].map((name) => row(name));
  assert.deepEqual(
    merge("antigravity", listed).filter((c) => c.send),
    [],
  );
  // Also for a CLI with no table.
  const names = ["model", "new", "resume", "fork"];
  const commands = merge("acp:some-agent", names.map((name) => row(name)));
  for (const name of names)
    assert.deepEqual(
      byName(commands, name).map((c) => c.description),
      [`own ${name}`],
    );
});

void test("a new command of a newer CLI needs no table row, and an unknown CLI needs no table", () => {
  assert.equal(byName(merge("kiro", [row("brand-new", ["bn"])]), "bn")[0]!.send, true);
  const custom = merge("acp:some-agent", [row("plan")]);
  assert.deepEqual(
    custom.slice(own.length - 1).map((c) => c.name),
    ["plan"],
  );
  assert.equal(merge("constructor").length, own.length - 1);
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
