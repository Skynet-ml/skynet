/**
 * What a local CLI's own tool call shows when it opens: the parsed shape of
 * its arguments and result, so the row draws a card for each kind of tool
 * (a file read, an edit, a search, a web lookup, a to-do list, a subagent, an
 * MCP tool) and never the raw arguments.
 */

import type { BackgroundState } from "@/shared/lib/subagent-transcript";
import type { AnsweredItem } from "@/shared/ui/agent/types";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { endedQuestions } from "./ask-user.ts";

export interface WebHit {
  title: string;
  url?: string;
}

export interface TodoItem {
  text: string;
  status: "pending" | "in_progress" | "completed";
}

/** What a wait or result tool says about one agent; empty fields are what it did not say. */
export interface AgentReport {
  id: string;
  name: string;
  state: BackgroundState | null;
  text: string;
  /** The fields that the others do not show, as JSON text. */
  rest: string;
}

export type NativeToolView =
  | { type: "read"; path: string; excerpt: string }
  | { type: "edit"; path: string; diff: string }
  | { type: "write"; path: string; content: string }
  /** `results` is null when the host did not say what it found. */
  | { type: "search"; query: string; scope: string; results: string[] | null }
  | { type: "web"; target: string; hits: WebHit[]; text: string }
  | { type: "todo"; items: TodoItem[] }
  | { type: "subagent"; description: string; prompt: string }
  | { type: "agents"; reports: AgentReport[]; note: string }
  | { type: "message"; to: string; text: string; outcome: string; failed: boolean }
  | { type: "questions"; items: AnsweredItem[]; declined: boolean; note: string }
  | { type: "mcp"; server: string; tool: string };

const READ_TOOLS = new Set(["read", "read_file", "notebookread", "view", "fs_read", "read_many_files"]);
const EDIT_TOOLS = new Set([
  "edit",
  "multiedit",
  "replace",
  "edit_file",
  "str_replace_editor",
  "str_replace_based_edit_tool",
]);
const WRITE_TOOLS = new Set(["write", "write_file", "create", "fs_write", "notebookedit"]);
const SEARCH_TOOLS = new Set([
  "glob",
  "grep",
  "search",
  "search_file_content",
  "codebase_search",
  "grep_search",
  "file_search",
  "ls",
  "list",
  "list_directory",
  "list_dir",
]);
const WEB_TOOLS = new Set(["fetch", "webfetch", "web_fetch", "websearch", "web_search", "google_web_search"]);
const TODO_TOOLS = new Set(["todowrite", "todoread", "write_todos", "update_plan"]);
const SUBAGENT_TOOLS = new Set(["task", "agent", "subagent", "spawn_subagent", "spawn_agent", "spawnagent"]);
// The tools that wait for agents or read their results, without "_" and with any MCP prefix removed.
const AGENT_RESULT_TOOLS = new Set([
  "taskoutput",
  "agentoutput",
  "agentoutputtool",
  "waitagent",
  "waitagents",
  "waitforagent",
  "waitforagents",
  "waitsubagent",
  "waitsubagents",
  "waitforsubagents",
  "getagentresult",
  "getsubagentresult",
  "readagent",
]);
const MESSAGE_TOOLS = new Set(["sendmessage", "sendinput", "messageagent"]);
const QUESTION_TOOLS = new Set(["askuserquestion", "askuser", "askquestion", "requestuserinput"]);

const PATH_KEYS = ["file_path", "filePath", "notebook_path", "absolute_path", "target_file", "path", "file"];
const MCP_RE = /^mcp__(.+?)__(.+)$/;

function text(v: unknown): string {
  return typeof v === "string" ? v : "";
}

function firstText(args: Record<string, unknown>, keys: readonly string[]): string {
  for (const k of keys) {
    const v = text(args[k]).trim();
    if (v) return v;
  }
  return "";
}

/** The result as plain text: a string, or the text parts of an MCP content list. */
export function resultText(result: unknown): string {
  if (typeof result === "string") return result;
  if (Array.isArray(result)) {
    return result
      .map((part) => (typeof part === "string" ? part : text((part as { text?: unknown } | null)?.text)))
      .filter(Boolean)
      .join("\n");
  }
  return "";
}

/** The non-empty lines of a text, each trimmed. */
function lines(value: string): string[] {
  return value
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
}

/** A unified diff of one replacement: its old lines removed, its new lines added. */
function replacementDiff(oldText: string, newText: string): string {
  const removed = oldText ? oldText.replace(/\n$/, "").split("\n").map((l) => `-${l}`) : [];
  const added = newText ? newText.replace(/\n$/, "").split("\n").map((l) => `+${l}`) : [];
  if (!removed.length && !added.length) return "";
  // The hunk header puts every line in a hunk, so a "-- note" or "++i;" line
  // reads as a changed line, never as a "---" or "+++" file header. The
  // tool does not say where the text sits, so the line numbers are 1.
  return [`@@ -1,${removed.length} +1,${added.length} @@`, ...removed, ...added].join("\n");
}

function editDiff(args: Record<string, unknown>): string {
  const edits = Array.isArray(args.edits) ? args.edits : [args];
  return edits
    .flatMap((e) => {
      if (typeof e !== "object" || e === null) return [];
      const r = e as Record<string, unknown>;
      const diff = replacementDiff(text(r.old_string ?? r.old_str ?? r.oldText), text(r.new_string ?? r.new_str ?? r.newText));
      return diff ? [diff] : [];
    })
    // Each replacement's own hunk header parts it from the one before.
    .join("\n");
}

const LINK_RE = /\[([^\]\n]+)\]\((https?:\/\/[^)\s]+)\)/g;

/** The titled links of a web result: from a list of hits, a JSON list in the text, or markdown links. */
export function webHits(result: unknown): WebHit[] {
  const fromList = (list: unknown[]): WebHit[] =>
    list.flatMap((h) => {
      if (typeof h !== "object" || h === null) return [];
      const r = h as Record<string, unknown>;
      const title = text(r.title).trim() || text(r.url).trim();
      return title ? [{ title, ...(text(r.url) ? { url: text(r.url) } : {}) }] : [];
    });
  if (Array.isArray(result) && result.some((h) => typeof (h as { title?: unknown } | null)?.title === "string")) {
    return fromList(result);
  }
  const body = resultText(result);
  // Claude's WebSearch result names its hits as "Links: [{"title":…,"url":…}]",
  // one such list for each search it ran.
  const seen = new Set<string>();
  const listed = [...body.matchAll(/\[\s*\{[\s\S]*?"url"[\s\S]*?\}\s*\]/g)].flatMap((json) => {
    try {
      const parsed: unknown = JSON.parse(json[0]);
      return Array.isArray(parsed) ? fromList(parsed) : [];
    } catch {
      // Not a JSON list: the markdown links below still apply.
      return [];
    }
  });
  const hits = listed.filter((hit) => {
    const key = hit.url ?? hit.title;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  if (hits.length) return hits;
  return [...body.matchAll(LINK_RE)].map((m) => ({ title: m[1]!, url: m[2]! }));
}

const TODO_STATUSES = new Set(["pending", "in_progress", "completed"]);

/** The items of a to-do or plan tool's list, in Claude's, Codex's and Gemini's shapes. */
export function todoItems(args: Record<string, unknown>): TodoItem[] {
  const list = Array.isArray(args.todos) ? args.todos : Array.isArray(args.plan) ? args.plan : [];
  return list.flatMap((t) => {
    if (typeof t !== "object" || t === null) return [];
    const r = t as Record<string, unknown>;
    const itemText = text(r.content ?? r.step ?? r.description ?? r.text).trim();
    if (!itemText) return [];
    const status = text(r.status);
    // A cancelled to-do is dropped work, not open work (OpenCode sends "cancelled").
    if (status === "cancelled") return [];
    return [{ text: itemText, status: TODO_STATUSES.has(status) ? (status as TodoItem["status"]) : "pending" }];
  });
}

/** The MCP server and tool a call names, from `mcp__server__tool` or a "server: tool" reason. */
export function mcpParts(tool: string, reason: string | null | undefined): { server: string; tool: string } {
  const m = MCP_RE.exec(tool);
  if (m) return { server: m[1]!, tool: m[2]! };
  const r = /^([^:\s]+):\s*(\S+)$/.exec(reason?.trim() ?? "");
  if (r && r[2] === tool) return { server: r[1]!, tool };
  return { server: "", tool };
}

/**
 * Read a text made only of `<tag>value</tag>` blocks, as Claude Code's task tools return it.
 *
 * Args:
 *   value: The result text.
 *
 * Returns:
 *   Each tag's text, or null for any other text.
 */
export function parseTagText(value: string): Record<string, string> | null {
  const out: Record<string, string> = {};
  let rest = value.trim();
  if (!rest.startsWith("<")) return null;
  while (rest) {
    const tag = /^<([a-z][a-z_-]*)>/.exec(rest)?.[1];
    if (!tag || Object.hasOwn(out, tag)) return null;
    // Command or agent output can hold any tag, so it ends at its last closing tag.
    const close = tag === "output" ? rest.lastIndexOf(`</${tag}>`) : rest.indexOf(`</${tag}>`);
    if (close < 0) return null;
    out[tag] = rest.slice(tag.length + 2, close).trim();
    rest = rest.slice(close + tag.length + 3).trim();
  }
  return out;
}

const AGENT_STATES: Record<string, BackgroundState> = {
  completed: "done",
  complete: "done",
  done: "done",
  success: "done",
  succeeded: "done",
  running: "running",
  working: "running",
  pending: "running",
  in_progress: "running",
  pending_init: "running",
  failed: "failed",
  error: "failed",
  errored: "failed",
  stopped: "stopped",
  killed: "stopped",
  cancelled: "stopped",
  canceled: "stopped",
  interrupted: "stopped",
  shutdown: "stopped",
};

function agentState(value: unknown): BackgroundState | null {
  const key = text(value).toLowerCase();
  return Object.hasOwn(AGENT_STATES, key) ? AGENT_STATES[key]! : null;
}

const AGENT_ID_KEYS = ["task_id", "agent_id", "agentId", "subagent_id", "id", "target"];
const AGENT_NAME_KEYS = ["description", "name", "title", "nickname"];
const AGENT_TEXT_KEYS = ["result", "output", "report", "response", "final_message", "summary", "message", "text", "error"];

/** Whether a value tells nothing. The one in entry-format.ts does not load in this file's Node tests. */
function blank(v: unknown): boolean {
  if (typeof v === "object") return v === null || Object.values(v).every(blank);
  return v === undefined || (typeof v === "string" && !v.trim());
}

const jsonText = (v: unknown): string => (blank(v) ? "" : JSON.stringify(v));

/** One agent's record; null when it names no agent and tells nothing of one. */
function agentRecord(value: unknown, id = ""): AgentReport | null {
  // Codex gives each agent as "running" or {"completed": "its last message"}.
  if (typeof value === "string") {
    const state = agentState(value);
    return id && state ? { id, name: "", state, text: "", rest: "" } : null;
  }
  if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
  const r = value as Record<string, unknown>;
  const [only, ...more] = Object.keys(r);
  if (id && only && !more.length && agentState(only) && (r[only] === null || typeof r[only] === "string")) {
    return { id, name: "", state: agentState(only), text: text(r[only]).trim(), rest: "" };
  }
  const keyOf = (keys: readonly string[]) => keys.find((k) => text(r[k]).trim()) ?? "";
  const idKey = keyOf(AGENT_ID_KEYS);
  const nameKey = keyOf(AGENT_NAME_KEYS);
  const textKey = keyOf(AGENT_TEXT_KEYS);
  const stateKey = ["status", "state"].find((k) => agentState(r[k])) ?? "";
  if (!id && !idKey && !nameKey) return null;
  const told = text(r[textKey]).trim();
  const shown = [idKey, nameKey, textKey, stateKey];
  return {
    id: text(r[idKey]).trim() || id,
    name: text(r[nameKey]).trim(),
    state: agentState(r[stateKey]),
    // Older Claude Code versions give the agent's raw JSON log here, which is not its report.
    text: /^\{"/.test(told) && !parseJsonText(told) ? "" : told,
    rest: jsonText(Object.fromEntries(Object.entries(r).filter(([k]) => !shown.includes(k)))),
  };
}

/** The agents a JSON result lists, as a list, one record, or a map by agent id, and what else it holds. */
function agentRecords(value: object): { reports: AgentReport[]; rest: object } {
  const all = value as Record<string, unknown>;
  const key = ["agents", "results", "tasks", "statuses", "status"].find((k) => typeof all[k] === "object" && all[k]);
  if (!key && !Array.isArray(value)) {
    const one = agentRecord(value);
    return one ? { reports: [one], rest: {} } : { reports: [], rest: value };
  }
  const list = key ? all[key] : value;
  const reports: AgentReport[] = [];
  const others: Record<string, unknown> = {};
  for (const [id, v] of Object.entries(list as object)) {
    const report = agentRecord(v, Array.isArray(list) ? "" : id);
    if (report) reports.push(report);
    else others[id] = v;
  }
  return { reports, rest: key ? { ...all, [key]: others } : others };
}

/** The agent ids a wait or result call asks for. */
function askedAgents(args: Record<string, unknown>): string[] {
  for (const key of ["task_ids", "agent_ids", "agentIds", "ids", "targets", "agents"]) {
    const list = args[key];
    if (Array.isArray(list)) return list.filter((v): v is string => typeof v === "string" && v !== "");
  }
  const id = firstText(args, AGENT_ID_KEYS);
  return id ? [id] : [];
}

/**
 * What a wait or result call tells about its agents; null when it reads a shell command's output.
 * Each part of the result shows once: with the agent it names, else in the note.
 */
function agentsView(args: Record<string, unknown>, result: unknown): NativeToolView | null {
  const asked = askedAgents(args);
  const body = resultText(result).trim();
  const tags = parseTagText(body);
  if (tags?.task_type && !tags.task_type.includes("agent")) return null;
  if (tags?.task_id) {
    // The host's own words about the read, not about the agent.
    delete tags.retrieval_status;
    delete tags.task_type;
  }
  const json = tags ?? (typeof result === "object" && result !== null && !body ? result : parseJsonText(body));
  let { reports, rest } = json ? agentRecords(json) : { reports: [], rest: {} };
  if (json && asked.length && !reports.some((r) => asked.includes(r.id) || asked.includes(r.name))) {
    // The result names no asked agent. It is the answer of the one asked agent, unless it has
    // a name or an id of its own, or the host's word on the time.
    const own = asked.length === 1 && !("timed_out" in json) ? agentRecord(json, asked[0]) : null;
    const answers = own && own.id === asked[0] && !own.name;
    reports = answers ? [own] : [];
    rest = answers ? {} : json;
  }
  for (const id of asked) {
    if (!reports.some((r) => r.id === id || r.name === id)) {
      reports.push({ id, name: "", state: null, text: "", rest: "" });
    }
  }
  if (!json && asked.length === 1) {
    reports[0]!.text = body;
    return { type: "agents", reports, note: "" };
  }
  // Codex says this on each wait; only a timeout is news.
  if ("timed_out" in rest && rest.timed_out === false) rest = { ...rest, timed_out: null };
  return { type: "agents", reports, note: json ? jsonText(rest) : body };
}

/** A message to another agent and what came of it; null when the call carries no text. */
function messageView(args: Record<string, unknown>, result: unknown): NativeToolView | null {
  const message = firstText(args, ["message", "content", "text", "input", "prompt"]);
  if (!message) return null;
  const body = resultText(result).trim();
  const json = body ? parseJsonText(body) : result;
  const record = typeof json === "object" && json !== null && !Array.isArray(json) ? (json as Record<string, unknown>) : null;
  return {
    type: "message",
    to: firstText(args, ["to", "recipient", "target", "agent_id", "agentId", "id"]),
    text: message,
    outcome: (record && firstText(record, ["message", "error", "status"])) || (json ? jsonText(json) : body),
    failed: record?.success === false,
  };
}

/** Claude's task list, one "#1 [completed] Title" line for each task; empty for any other text. */
function taskListItems(body: string): TodoItem[] {
  return lines(body).flatMap((line) => {
    const m = /^#\S+\s+\[(pending|in_progress|completed)\]\s+(.+)$/.exec(line);
    return m ? [{ text: m[2]!, status: m[1] as TodoItem["status"] }] : [];
  });
}

/** The tool names a tool search found, from its references or its schema text; null when it names none. */
function foundTools(result: unknown): string[] | null {
  if (Array.isArray(result)) {
    const names = result.map((part) => text((part as { tool_name?: unknown } | null)?.tool_name)).filter(Boolean);
    if (names.length) return names;
  }
  const body = resultText(result);
  const names = [...body.matchAll(/<function>.*?"name":\s*"([^"]+)"/g)].map((m) => m[1]!);
  if (names.length) return names;
  // Chats saved before the names were kept hold an empty result, which does not mean that nothing was found.
  return body.trim() ? lines(body) : null;
}

/**
 * The card a local CLI's tool call opens to; null when the call has no
 * card of its own and shows its arguments and result as a key/value table.
 */
export function nativeToolView(
  tool: string,
  kind: unknown,
  args: Record<string, unknown>,
  result: unknown,
  reason?: string | null,
): NativeToolView | null {
  const agentTool = tool.replace(/^mcp__.+?__/, "").toLowerCase().replaceAll("_", "");
  if (AGENT_RESULT_TOOLS.has(agentTool)) return agentsView(args, result);
  if (kind === "mcp_tool" || MCP_RE.test(tool)) {
    return { type: "mcp", ...mcpParts(tool, reason) };
  }
  const name = tool.toLowerCase();
  const path = firstText(args, PATH_KEYS);
  // Other tools also use the name "wait"; Codex's names its agents.
  if (agentTool === "wait" && askedAgents(args).length) return agentsView(args, result);
  if (MESSAGE_TOOLS.has(agentTool)) return messageView(args, result);
  if (QUESTION_TOOLS.has(agentTool)) {
    const body = resultText(result);
    const ended = endedQuestions(args, body ? (parseJsonText(body) ?? body) : result);
    return ended && { type: "questions", ...ended };
  }
  if (name === "tasklist") {
    const items = taskListItems(resultText(result));
    return items.length ? { type: "todo", items } : null;
  }
  if (name === "toolsearch") {
    const query = firstText(args, ["query"]);
    return query ? { type: "search", query, scope: "", results: foundTools(result) } : null;
  }
  if (TODO_TOOLS.has(name)) {
    const items = todoItems(args);
    return items.length ? { type: "todo", items } : null;
  }
  if (SUBAGENT_TOOLS.has(name) || kind === "subagent") {
    const description = firstText(args, ["description", "agentPath", "name"]);
    const prompt = firstText(args, ["prompt", "task", "message"]);
    return { type: "subagent", description, prompt };
  }
  if (EDIT_TOOLS.has(name) && path) {
    const diff = editDiff(args);
    if (diff) return { type: "edit", path, diff };
  }
  if (WRITE_TOOLS.has(name) && path) {
    // Untrimmed: the file's first line keeps its indentation.
    const content = ["content", "file_text", "text", "new_source"].map((k) => text(args[k])).find((v) => v.trim()) ?? "";
    return { type: "write", path, content };
  }
  if (READ_TOOLS.has(name) && path) {
    return { type: "read", path, excerpt: resultText(result) };
  }
  if (SEARCH_TOOLS.has(name)) {
    const query = firstText(args, ["pattern", "query", "regex", "glob"]);
    const scope = firstText(args, ["path", "dir_path", "directory", "include", "glob"]);
    if (!query && !scope) return null;
    return {
      type: "search",
      query: query || scope,
      scope: query && scope !== query ? scope : "",
      results: Array.isArray(result) ? result.filter((r): r is string => typeof r === "string") : lines(resultText(result)),
    };
  }
  if (WEB_TOOLS.has(name) || kind === "web_search") {
    // Codex names the query only when the search ends, as the first line of the result.
    const target =
      firstText(args, ["url", "query", "q", "prompt"]) || (resultText(result).split("\n")[0] ?? "").trim();
    if (!target || target.startsWith("Links:")) return null;
    const hits = webHits(result);
    // A hit list carries no prose. Text keeps the answer around its links: only
    // Claude's "Links: [...]" blocks and the header that repeats the query go.
    const text = Array.isArray(result)
      ? ""
      : resultText(result)
          // Claude Code ends a web search with a note to the model.
          .replace(/^(Web search results for query: [\s\S]*?)\s*REMINDER: You MUST include the sources above[^\n]*\s*$/, "$1")
          .replace(/^Web search results for query: "[^"\n]*"\s*/, "")
          .replace(/Links:\s*\[\s*\{[\s\S]*?\}\s*\]/g, "")
          .replace(/\n{3,}/g, "\n\n")
          .trim();
    return { type: "web", target, hits, text: text === target ? "" : text };
  }
  return null;
}

/** A JSON object or list held in a result string, as MCP tools return it; null for any other text. */
export function parseJsonText(value: string): Record<string, unknown> | unknown[] | null {
  const t = value.trim();
  if (!/^[[{]/.test(t)) return null;
  // JSON.parse rounds integers past 2^53 (a bigint id), so a long one outside a string becomes text.
  const exact = t.replace(/"[^"\\]*(?:\\.[^"\\]*)*"|(?<![\w.])-?\d{16,}(?![\w.])/g, (m) =>
    m.startsWith('"') ? m : `"${m}"`,
  );
  try {
    const parsed: unknown = JSON.parse(exact);
    return typeof parsed === "object" && parsed !== null ? (parsed as Record<string, unknown> | unknown[]) : null;
  } catch {
    return null;
  }
}
