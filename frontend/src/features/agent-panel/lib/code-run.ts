import type { AgentToolCall } from "@/shared/ui/agent/types";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { parseJsonText } from "./native-tool-view.ts";

/** How many finished calls stay next to the running ones below a script's line. */
const RECENT_CALLS = 6;

/** How many changes of a script stay below its line, also after it ends. */
const STANDING_CALLS = 20;

/** The backend keeps back no row of a script before it sent this many (SHOWN_CALLS in code_mode.py). */
export const SHOWN_CALLS = 100;

/** Whether a call is a script of code mode; its own calls name it as their parent. */
export function isCodeRun(call: Pick<AgentToolCall, "payload">): boolean {
  return call.payload?.kind === "code";
}

/** The scripts among a turn's calls and everything that ran inside them. A call comes after its parent. */
export function scriptCallIds(calls: readonly AgentToolCall[]): Set<string> {
  const ids = new Set<string>();
  for (const call of calls) {
    const parent = call.payload?.parentId;
    if (isCodeRun(call) || (typeof parent === "string" && ids.has(parent))) ids.add(call.id);
  }
  return ids;
}

/** How a script ended, as the row words it. */
export type CodeRunState = "ok" | "refused" | "declined" | "time" | "limit" | "stopped" | "error";

/** What a finished script's row shows. */
export interface CodeRunOutcome {
  state: CodeRunState;
  /** The printed text and the returned value, each JSON value parsed. */
  output: unknown[];
  /** The script's own error. */
  error: string;
  /** Whether a part of the output is missing here. */
  cut: boolean;
  /** The calls with a row plus those in `more`, as the backend counted them; null when the script gave no report. */
  calls: number | null;
  /** The calls that have no row, because the script made very many. */
  more: { changes: number; reads: number };
}

const count = (value: unknown): number =>
  typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;

const STATES: readonly unknown[] = ["ok", "refused", "declined", "time", "limit", "stopped", "error"];

/** Split printed text into plain text and the JSON values in it, so no raw JSON shows. */
export function printedParts(text: string): unknown[] {
  if (parseJsonText(text)) return [text];
  const parts: unknown[] = [];
  let plain: string[] = [];
  const flush = () => {
    const joined = plain.join("\n").trim();
    if (joined) parts.push(joined);
    plain = [];
  };
  const lines = text.split("\n");
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]!;
    // A label can stand before a value that starts with a key. Other brackets are prose or code.
    const at = /^\s/.test(line) ? -1 : line.search(/^[[{]|\[?\{"|[[{]$/);
    let value = at < 0 ? null : parseJsonText(line.slice(at));
    let last = i;
    const opener = at < 0 ? "" : line.slice(at).trim();
    if (!value && (opener === "{" || opener === "[")) {
      // An indented value ends at the first closing bracket that has no indent.
      const end = lines.indexOf(opener === "{" ? "}" : "]", i + 1);
      if (end > 0) value = parseJsonText([opener, ...lines.slice(i + 1, end + 1)].join("\n"));
      if (value) last = end;
    }
    if (!value || (at > 0 && Object.keys(value).length === 0)) {
      last = i;
      plain.push(line);
      continue;
    }
    plain.push(line.slice(0, at));
    flush();
    parts.push(value);
    i = last;
  }
  flush();
  return parts;
}

/** What to show of a finished script. Its `result` is the model's text and never shows after a failure. */
export function codeRunOutcome(call: Pick<AgentToolCall, "payload" | "status">): CodeRunOutcome {
  const raw = call.payload?.outcome;
  const saved = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : null;
  const more = (saved?.more ?? {}) as Record<string, unknown>;
  const stopped = call.payload?.stopped === true;
  const ok = call.status !== "error" && !stopped;
  const result = call.payload?.result;
  const parts = saved
    ? Array.isArray(saved.output)
      ? (saved.output as unknown[])
      : []
    : ok && result !== undefined && result !== null && result !== ""
      ? [result]
      : [];
  return {
    state: STATES.includes(saved?.state)
      ? (saved!.state as CodeRunState)
      : stopped
        ? "stopped"
        : ok
          ? "ok"
          : "error",
    output: parts.flatMap((part) => (typeof part === "string" ? printedParts(part) : [part])),
    error: typeof saved?.error === "string" ? saved.error : "",
    cut: saved?.cut === true,
    calls: count(saved?.calls) || null,
    more: { changes: count(more.changes), reads: count(more.reads) },
  };
}

/** The code in a script's arguments; empty when the saved row has none. */
export function codeOf(args: unknown): string {
  const code = args && typeof args === "object" ? (args as Record<string, unknown>).code : null;
  return typeof code === "string" ? code.trim() : "";
}

/**
 * The calls that show below a script's line with no click: the latest of those that `stands` keeps
 * there, each card, and while the script runs each running call and the latest others.
 */
export function openCalls(
  calls: readonly AgentToolCall[],
  running: boolean,
  stands: (call: AgentToolCall) => boolean = () => false,
  isCard: (call: AgentToolCall) => boolean = () => false,
): AgentToolCall[] {
  const shown = new Set(calls.filter(stands).slice(-STANDING_CALLS));
  for (const c of calls.filter(isCard)) shown.add(c);
  if (running) {
    for (const c of calls.filter((c) => c.status !== "running").slice(-RECENT_CALLS)) shown.add(c);
  }
  return calls.filter((c) => shown.has(c) || (running && c.status === "running"));
}
