import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";

// msg() returns the key, so each assertion names the catalog entry the card shows.
const toolMetaSource = readFileSync(new URL("./tool-meta.ts", import.meta.url), "utf8");
const iconNames = [...toolMetaSource.matchAll(/^ {2}(\w+),$/gm)].map((m) => m[1]);
const stubs: Record<string, string> = {
  "@/shared/lib/messages": "export const msg = (k) => k; export const formatMsg = (k) => k;",
  "@/shared/lib/terms": "export const TERMS = new Proxy({}, { get: (_, k) => String(k) });",
  "@/shared/ui/icons": iconNames.map((name) => `export const ${name} = ${JSON.stringify(name)};`).join(""),
  "@/shared/ui/hook-icon": 'export const HookIcon = "HookIcon";',
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}` };
    }
    return nextResolve(specifier, context);
  },
});

const { TOOL_META, getToolLabel, getToolMeta, getToolTitle, kindIcon, nativeToolVerb, toolInText } =
  await import("./tool-meta.ts");
const { knownTools, noteTools, subscribeKnownTools, withTools } = await import("./known-tools.ts");
const inText = (name: string, marked: boolean) => toolInText(name, marked, knownTools("c1"));

const catalogs = ["en", "he"].map(
  (locale) =>
    JSON.parse(
      readFileSync(new URL(`../../../../../i18n/locales/ui/${locale}.json`, import.meta.url), "utf8"),
    ) as Record<string, string>,
);

test("the to-do row and the Back button of the background tasks are translated in every base catalog", () => {
  const folder = new URL("../../../../../i18n/locales/ui/", import.meta.url);
  const read = (file: string): Record<string, string> =>
    JSON.parse(readFileSync(new URL(file, folder), "utf8"));
  const english = read("en.json");
  assert.equal(english["agent.subagents.back"], "Back to background tasks");
  const base = readdirSync(folder).filter(
    (file) => file.endsWith(".json") && file !== "en.json" && "agent.subagents.back" in read(file),
  );
  assert.equal(base.length, 16);
  for (const file of base) {
    const catalog = read(file);
    for (const key of ["agent.tool.todo_write.title", "agent.subagents.back"]) {
      assert.ok(catalog[key], `${file} ${key}`);
      assert.notEqual(catalog[key], english[key], `${file} ${key}`);
    }
  }
});

test("the screen moves' approval cards name the move, not the generic tool action", () => {
  const cases = [
    ["continue_to_next_screen", "agent.tool.continue_to_next_screen", "FlowArrow"],
    ["go_back_to_screen", "agent.tool.go_back_to_screen", "ClockCounterClockwise"],
  ] as const;
  for (const [tool, prefix, icon] of cases) {
    const meta = getToolMeta(tool);
    assert.equal(meta.title, `${prefix}.title`);
    assert.equal(meta.description, `${prefix}.description`);
    assert.equal(meta.confirmLabel, "agent.tool.screen_move.confirm");
    assert.equal(meta.severity, "info");
    assert.equal(meta.icon, icon);
    for (const key of [meta.title, meta.description, meta.confirmLabel]) {
      for (const catalog of catalogs) assert.ok(catalog[key], `${key} is missing from a UI catalog`);
    }
  }
});

test("the screen moves' rows keep their receipt titles", () => {
  assert.equal(getToolTitle("continue_to_next_screen"), "agent.screen_nav.continued");
  assert.equal(getToolTitle("go_back_to_screen"), "agent.screen_nav.back_running");
});

test("the chat's launch asks with its own card, and open_tab and start have titles (SKY-1149, SKY-1164)", () => {
  const cases = [["launch_optimization", "warning", "ChartLineUp"]] as const;
  for (const [tool, severity, icon] of cases) {
    const meta = getToolMeta(tool);
    const prefix = `agent.tool.${tool}`;
    assert.equal(meta.title, `${prefix}.title`);
    assert.equal(meta.description, `${prefix}.description`);
    assert.equal(meta.confirmLabel, `${prefix}.confirm`);
    assert.equal(meta.severity, severity);
    assert.equal(meta.icon, icon);
    for (const key of [meta.title, meta.description, meta.confirmLabel]) {
      for (const catalog of catalogs) assert.ok(catalog[key], `${key} is missing from a UI catalog`);
    }
  }
  assert.equal(getToolTitle("open_tab"), "agent.tool.open_tab.title");
  // A start asks nothing, so it has only a title and an icon (SKY-1164).
  assert.equal(getToolTitle("start_optimization"), "agent.tool.start_optimization.title");
  assert.equal(getToolMeta("start_optimization").icon, "FlowArrow");
  assert.equal(TOOL_META.start_optimization, undefined);
  for (const catalog of catalogs) assert.ok(catalog["agent.tool.start_optimization.title"]);
  assert.equal(getToolMeta("open_tab").icon, "ArrowSquareOut");
  for (const catalog of catalogs) assert.ok(catalog["agent.tool.open_tab.title"]);
});

test("the local CLIs' own tools get their verb and icon, in any case (SKY-1293)", () => {
  const cases = [
    ["Bash", "agent_run.transcript.verb.running", "TerminalWindow"],
    ["shell", "agent_run.transcript.verb.running", "TerminalWindow"],
    ["run_shell_command", "agent_run.transcript.verb.running", "TerminalWindow"],
    ["execute_bash", "agent_run.transcript.verb.running", "TerminalWindow"],
    ["Read", "agent_run.transcript.verb.reading", "FileCode"],
    ["read_file", "agent_run.transcript.verb.reading", "FileCode"],
    ["fs_read", "agent_run.transcript.verb.reading", "FileCode"],
    ["Edit", "agent_run.transcript.verb.editing", "PencilSimple"],
    ["apply_patch", "agent_run.transcript.verb.editing", "PencilSimple"],
    ["str_replace_editor", "agent_run.transcript.verb.editing", "PencilSimple"],
    ["Grep", "agent.tool.verb.search.running", "MagnifyingGlass"],
    ["list_directory", "agent.tool.verb.list.running", "FolderOpen"],
    ["WebFetch", "agent.tool.verb.web.running", "Globe"],
    ["fetch", "agent.tool.verb.web.running", "Globe"],
  ] as const;
  for (const [tool, label, icon] of cases) {
    assert.equal(getToolLabel(tool, "running"), label, tool);
    assert.equal(getToolMeta(tool).icon, icon, tool);
  }
  assert.equal(getToolLabel("Bash", "done"), "agent_run.transcript.verb.ran");
  // A step with no verb keeps its own name and gets an icon.
  assert.equal(getToolLabel("update_plan", "running"), "update plan");
  assert.equal(getToolMeta("update_plan").icon, "ListChecks");
  // The to-do list's row, from a CLI or the agent's own TodoWrite, says it was updated.
  assert.equal(getToolLabel("TodoWrite", "done"), "agent.tool.todo_write.title");
  assert.equal(getToolMeta("TodoWrite").icon, "ListChecks");
  for (const [tool, key] of [
    ["TaskCreate", "task_create"],
    ["TaskUpdate", "task_update"],
    ["TaskList", "task_list"],
    ["TaskGet", "task_get"],
  ] as const) {
    assert.equal(getToolLabel(tool, "done"), `agent.tool.${key}.title`);
    assert.equal(getToolMeta(tool).icon, "ListChecks");
  }
  assert.equal(getToolMeta("Task").icon, "AgentRobot");
});

test("a script has its own words in the running and the done form", () => {
  assert.equal(getToolLabel("run_code", "running"), "agent.code_run.running");
  assert.equal(getToolLabel("run_code", "done"), "agent.code_run.done");
  assert.equal(getToolMeta("run_code").icon, "FileJs");
});

test("an MCP tool keeps its own name without the server prefix, and an unknown one falls back", () => {
  assert.equal(getToolTitle("mcp__github__create_issue"), "create issue");
  assert.equal(getToolTitle("tavily__tavily_search"), "tavily search");
  assert.equal(getToolTitle("ScheduleWakeup"), "Schedule wakeup");
  assert.equal(getToolTitle("SendMessage"), "agent.tool.send_message.title");
  assert.equal(getToolTitle("AskUserQuestion"), "agent.tools.label.ask_user");
  assert.equal(getToolTitle("TaskOutput"), "agent.tool.task_result.title");
  assert.equal(getToolMeta("mcp__github__create_issue").icon, "Plug");
  assert.equal(getToolMeta("mcp__fs_server__read_file").icon, "FileCode");
  assert.equal(getToolMeta("some_new_tool").icon, "Check");
  assert.equal(getToolLabel("some_new_tool", "done"), "some new tool");
  // A Skynet tool of a CLI tool's name keeps its own entry.
  assert.equal(getToolMeta("launch_optimization").icon, "ChartLineUp");
});

test("Codex's item names get a verb and icon, and a call's kind picks T3 Code's icon", () => {
  assert.equal(getToolLabel("commandExecution", "running"), "agent_run.transcript.verb.running");
  assert.equal(getToolMeta("commandExecution").icon, "TerminalWindow");
  assert.equal(getToolLabel("fileChange", "running"), "agent_run.transcript.verb.editing");
  assert.equal(getToolMeta("fileChange").icon, "PencilSimple");
  assert.equal(getToolMeta("subagent").icon, "AgentRobot");
  const kinds = [
    ["command", "TerminalWindow"],
    ["file_change", "PencilSimple"],
    ["file_read", "Eye"],
    ["web_search", "Globe"],
    ["mcp_tool", "Plug"],
    ["subagent", "AgentRobot"],
  ] as const;
  for (const [kind, icon] of kinds) assert.equal(kindIcon(kind), icon, kind);
  // An "other" call keeps its own tool's icon, else gets the wrench.
  assert.equal(kindIcon("other", "TodoWrite"), "ListChecks");
  assert.equal(kindIcon("other", "made_up"), "Wrench");
  assert.equal(kindIcon(undefined), undefined);
  assert.equal(kindIcon("toString"), undefined);
});

test("each built-in browser tool has its own row title and icon", () => {
  const tools = [
    "navigate",
    "read_page",
    "find",
    "get_page_text",
    "form_input",
    "computer",
    "javascript_tool",
    "read_console_messages",
    "read_network_requests",
    "resize_window",
    "browser_batch",
    "tabs_context",
    "tabs_create",
    "tabs_select",
    "tabs_close",
  ];
  for (const tool of tools) {
    assert.equal(getToolTitle(tool), `agent.tool.browser.${tool}.title`, tool);
    assert.notEqual(getToolMeta(tool).icon, "Check", tool);
  }
  assert.equal(getToolMeta("navigate").icon, "Compass");
});

test("each computer-use tool has its own row title and icon", () => {
  // The backend's own list, so a new tool there fails here until it has a title and an icon.
  const source = readFileSync(
    new URL(
      "../../../../../backend/core/service_gateway/agents/computer_tools.py",
      import.meta.url,
    ),
    "utf8",
  );
  const specs = source.slice(source.indexOf("_SPECS: "), source.indexOf("COMPUTER_TOOLS = "));
  const tools = [...specs.matchAll(/^ {4}"(\w+)": \(/gm)].map((match) => match[1]!);
  assert.equal(tools.length, 26);
  for (const tool of tools) {
    assert.equal(getToolTitle(tool), `agent.tool.computer.${tool}.title`, tool);
    assert.notEqual(getToolMeta(tool).icon, "Check", tool);
  }
  assert.equal(getToolMeta("app_click").icon, "HandPointing");
});

test("a local CLI's tool gives the verb its step is counted under", () => {
  assert.equal(nativeToolVerb("Bash"), "run");
  assert.equal(nativeToolVerb("Edit"), "edit");
  assert.equal(nativeToolVerb("mcp__files__Read"), "read");
  assert.equal(nativeToolVerb("WebSearch"), "web");
  assert.equal(nativeToolVerb("TodoWrite"), undefined);
  assert.equal(nativeToolVerb("start_optimization"), undefined);
});

test("a tool that an agent has shows its title and icon in text", () => {
  noteTools("c1", ["read_file", "exec_command", "run_code", "TodoWrite", "mcp__skynet__fetch_url", "share_plan"]);
  assert.deepEqual(inText("read_file", false), { title: "Read file", icon: getToolMeta("read_file").icon });
  assert.equal(inText("exec_command", false)?.title, "Exec command");
  // The receipt title ("Ran code") would be wrong in a sentence.
  assert.equal(inText("run_code", false)?.title, "Agent.code_run.title");
  assert.equal(inText("TodoWrite", false)?.title.toLowerCase(), "todo write");
  assert.deepEqual(inText("mcp__skynet__fetch_url", false), inText("fetch_url", false));
  assert.equal(inText("share_plan", false)?.title, "Share plan");
});

test("a connector's tool needs no entry of its own, and text can name it without its connector", () => {
  assert.equal(inText("resolve-library-id", false), null);
  noteTools("c1", ["mcp__docs__resolve-library-id", "tavily__tavily_extract", "mcp__docs__lookup"]);
  assert.ok(inText("resolve-library-id", false));
  assert.ok(inText("mcp__docs__resolve-library-id", true));
  assert.ok(inText("tavily_extract", false));
  // No tool gets the check mark, which reads as "done".
  assert.notEqual(inText("tavily_extract", false)?.icon, getToolMeta("no_such_tool").icon);
  // One plain word is too common to stand for a connector's tool.
  assert.equal(inText("lookup", true), null);
  assert.ok(inText("mcp__docs__lookup", true));
});

test("an ordinary word is a tool only where the text marks it as code", () => {
  const words = ["subagent", "search", "Bash", "Read"];
  // Even as code these mostly name a field or a command.
  const fields = ["type", "key", "find", "delete"];
  noteTools("c1", [...words, ...fields]);
  for (const word of words) {
    assert.equal(inText(word, false), null, word);
    assert.ok(inText(word, true), word);
  }
  for (const word of fields) assert.equal(inText(word, true), null, word);
});

test("a word that is no tool of an agent stays text", () => {
  for (const word of ["READ_FILE", "read_files", "click_element", "mcp__other__thing", "constructor", "toString", ""]) {
    assert.equal(inText(word, false), null, word);
    assert.equal(inText(word, true), null, word);
  }
});

test("only a new tool changes a chat's known tools", () => {
  const before = knownTools("c1");
  noteTools("c1", ["read_file", ""]);
  assert.equal(knownTools("c1"), before);
  noteTools("c1", ["brand_new"]);
  assert.notEqual(knownTools("c1"), before);
});

test("a chat never shows a tool that only another chat had", () => {
  noteTools("a", ["mcp__docs__fetch_page"]);
  noteTools("b", ["mcp__pay__run_payroll"]);
  const shows = (chat: string | null, name: string) => toolInText(name, true, knownTools(chat)) !== null;
  assert.deepEqual([shows("a", "fetch_page"), shows("a", "run_payroll")], [true, false]);
  assert.deepEqual([shows("b", "fetch_page"), shows("b", "run_payroll")], [false, true]);
  // A chat with no id yet, or with no noted tool, has none.
  assert.deepEqual([shows(null, "fetch_page"), shows("c", "fetch_page")], [false, false]);
});

test("another chat's tools leave a chat's map as it is, and a known tool wakes no listener", () => {
  noteTools("a", ["one_tool"]);
  const before = knownTools("a");
  let calls = 0;
  const stop = subscribeKnownTools(() => calls++);
  noteTools("a", ["one_tool"]);
  assert.equal(calls, 0);
  noteTools("b", ["other_tool"]);
  assert.equal(calls, 1);
  assert.equal(knownTools("a"), before);
  stop();
});

test("the calls of a chat's messages add to its tools and not to the store", () => {
  const noted = knownTools("a");
  assert.equal(withTools(noted, ["one_tool"]), noted);
  assert.ok(toolInText("old_call", false, withTools(noted, ["mcp__x__old_call"])));
  assert.equal(knownTools("a").has("old_call"), false);
});

test("the chat tools have a title, and the ones that ask have a confirm text", () => {
  for (const tool of ["run_schedule_now", "start_chat", "update_chat", "add_mcp_server"]) {
    const meta = getToolMeta(tool);
    assert.notDeepEqual(meta, getToolMeta("no_such_tool"), tool);
    for (const key of [meta.title, meta.description, meta.confirmLabel])
      for (const catalog of catalogs) assert.ok(catalog[key as string], `${tool} ${key}`);
  }
  for (const tool of ["find_chats", "read_chat", "send_to_user"])
    for (const catalog of catalogs) assert.ok(catalog[getToolTitle(tool)], tool);
});
