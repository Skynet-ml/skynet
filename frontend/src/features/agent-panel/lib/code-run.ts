import type { AgentToolCall } from "@/shared/ui/agent/types";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { parseJsonText } from "./native-tool-view.ts";

/** How many finished calls stay next to the running ones below a script's line. */
const RECENT_CALLS = 6;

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
export type CodeRunState = "ok" | "declined" | "time" | "limit" | "stopped" | "error";

/** What a finished script's row shows. */
export interface CodeRunOutcome {
  state: CodeRunState;
  /** The printed text and the returned value, each JSON value parsed. */
  output: unknown[];
  /** The script's own error. */
  error: string;
  /** Whether a part of the output is missing here. */
  cut: boolean;
}

const STATES: readonly unknown[] = ["ok", "declined", "time", "limit", "stopped", "error"];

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
    const at = line.search(/[[{]/);
    let value = at < 0 ? null : parseJsonText(line.slice(at));
    let last = i;
    const opener = at < 0 ? "" : line.slice(at).trim();
    if (!value && (opener === "{" || opener === "[")) {
      // An indented value ends at the first closing bracket that has no indent.
      const end = lines.indexOf(opener === "{" ? "}" : "]", i + 1);
      if (end > 0) value = parseJsonText([opener, ...lines.slice(i + 1, end + 1)].join("\n"));
      if (value) last = end;
    }
    if (!value) {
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
  };
}

/** The code of a script; empty when the saved row has none. */
export function codeOf(call: Pick<AgentToolCall, "payload">): string {
  const args = call.payload?.arguments;
  const code = args && typeof args === "object" ? (args as Record<string, unknown>).code : null;
  return typeof code === "string" ? code.trim() : "";
}

/** The calls to show while a script runs: each one that still runs, and the latest others. */
export function liveCalls(calls: readonly AgentToolCall[]): AgentToolCall[] {
  const recent = new Set(calls.filter((c) => c.status !== "running").slice(-RECENT_CALLS));
  return calls.filter((c) => c.status === "running" || recent.has(c));
}
