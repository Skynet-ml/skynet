import type { AgentToolCall } from "@/shared/ui/agent/types";

/** How many finished calls stay next to the running ones below a script's line. */
const RECENT_CALLS = 6;

/** Whether a call is a script of code mode; its own calls name it as their parent. */
export function isCodeRun(call: Pick<AgentToolCall, "payload">): boolean {
  return call.payload?.kind === "code";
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
