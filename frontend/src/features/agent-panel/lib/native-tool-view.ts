/**
 * What a local CLI's own tool call shows when it opens: the parsed shape of
 * its arguments and result, so the row draws a card for each kind of tool
 * (a file read, an edit, a search, a web lookup, a to-do list, a subagent, an
 * MCP tool) and never the raw arguments.
 */

export interface WebHit {
  title: string;
  url?: string;
}

export interface TodoItem {
  text: string;
  status: "pending" | "in_progress" | "completed";
}

export type NativeToolView =
  | { type: "read"; path: string; excerpt: string }
  | { type: "edit"; path: string; diff: string }
  | { type: "write"; path: string; content: string }
  | { type: "search"; query: string; scope: string; results: string[] }
  | { type: "web"; target: string; hits: WebHit[]; text: string }
  | { type: "todo"; items: TodoItem[] }
  | { type: "subagent"; description: string; prompt: string; agentType: string }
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
const WRITE_TOOLS = new Set(["write", "write_file", "create", "fs_write"]);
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
const SUBAGENT_TOOLS = new Set(["task", "agent", "subagent"]);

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
  if (kind === "mcp_tool" || MCP_RE.test(tool)) {
    return { type: "mcp", ...mcpParts(tool, reason) };
  }
  const name = tool.toLowerCase();
  const path = firstText(args, PATH_KEYS);
  if (TODO_TOOLS.has(name)) {
    const items = todoItems(args);
    return items.length ? { type: "todo", items } : null;
  }
  if (SUBAGENT_TOOLS.has(name) || kind === "subagent") {
    const description = firstText(args, ["description", "agentPath", "name"]);
    const prompt = firstText(args, ["prompt", "task", "message"]);
    if (!description && !prompt) return null;
    return { type: "subagent", description, prompt, agentType: firstText(args, ["subagent_type", "agent_type"]) };
  }
  if (EDIT_TOOLS.has(name) && path) {
    const diff = editDiff(args);
    if (diff) return { type: "edit", path, diff };
  }
  if (WRITE_TOOLS.has(name) && path) {
    // Untrimmed: the file's first line keeps its indentation.
    const content = ["content", "file_text", "text"].map((k) => text(args[k])).find((v) => v.trim()) ?? "";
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
    const target = firstText(args, ["url", "query", "q", "prompt"]);
    if (!target) return null;
    const hits = webHits(result);
    // A hit list carries no prose. Text keeps the answer around its links: only
    // Claude's "Links: [...]" blocks and the header that repeats the query go.
    const text = Array.isArray(result)
      ? ""
      : resultText(result)
          .replace(/^Web search results for query: "[^"\n]*"\s*/, "")
          .replace(/Links:\s*\[\s*\{[\s\S]*?\}\s*\]/g, "")
          .replace(/\n{3,}/g, "\n\n")
          .trim();
    return { type: "web", target, hits, text };
  }
  return null;
}

/** A JSON object or list held in a result string, as MCP tools return it; null for any other text. */
export function parseJsonText(value: string): Record<string, unknown> | unknown[] | null {
  const t = value.trim();
  if (!/^[[{]/.test(t)) return null;
  // JSON.parse rounds integers past 2^53 (a bigint id); keep such text raw so no wrong number shows.
  if (/(?<![\w.])-?\d{16,}(?![\w.])/.test(t)) return null;
  try {
    const parsed: unknown = JSON.parse(t);
    return typeof parsed === "object" && parsed !== null ? (parsed as Record<string, unknown> | unknown[]) : null;
  } catch {
    return null;
  }
}
