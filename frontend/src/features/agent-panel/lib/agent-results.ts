/**
 * What a subagent reported, and which agents a wait or result call is about.
 * A background agent's own call ends at its launch, so its report comes from
 * the text it wrote last, which the chat keeps on that call.
 */

import type { BackgroundState, SubagentItem } from "@/shared/lib/subagent-transcript";
import type { AgentToolCall } from "@/shared/ui/agent/types";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { backgroundOf, subagentEnd, transcriptOf } from "../../../shared/lib/subagent-transcript.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { resultText } from "./native-tool-view.ts";
import type { AgentReport } from "./native-tool-view";

/** One agent of a wait or result call, as its row shows it. */
export interface WaitedAgent {
  id: string;
  /** Empty when neither the call nor the chat names the agent. */
  name: string;
  state: BackgroundState | null;
  /** Why it ended, when `state` is the agent's own end. */
  reason: string | null;
  /** Empty when the chat holds no report. */
  report: string;
  /** What else the result told of the agent, as JSON text. */
  rest: string;
}

const LAUNCH_RE = /^Async agent launched successfully/;
// Saved chats hold an ACP subagent's stop reason as its result; its answer is in its transcript.
const ACP_STOP_RE = /^(?:end_turn|max_tokens|max_turn_requests|refusal|cancelled|completed)$/;

/**
 * Read a subagent's final report.
 *
 * Args:
 *   call: The subagent call.
 *
 * Returns:
 *   The report as the agent wrote it, or "" when the chat holds none.
 */
export function subagentReport(call: AgentToolCall): string {
  const { status } = subagentEnd(call);
  // A stopped or failed call's result is the host's notice, not a report.
  if (status !== "done") return "";
  const result = resultText(call.payload?.result).trim();
  const notice = LAUNCH_RE.test(result) || (call.tool === "subagent" && ACP_STOP_RE.test(result));
  if (result && call.payload?.background !== true && !notice) {
    // Claude Code adds the agent's id, its worktree and its usage for the model, after the report.
    return result
      .replace(/\s*<usage>[\s\S]*?<\/usage>\s*$/, "")
      .replace(/(?:^|\n)\s*agentId: [\w-]+(?: \([^\n]*\))?(?:\n(?:worktreePath|worktreeBranch): [^\n]*)*\s*$/, "")
      .trim();
  }
  return transcriptOf(call.payload).findLast((e) => e.kind === "text")?.text.trim() ?? "";
}

function field(call: AgentToolCall, key: string): string {
  const args = call.payload?.arguments as Record<string, unknown> | undefined;
  const value = args?.[key];
  return typeof value === "string" ? value.trim() : "";
}

/**
 * Name a subagent: its description, else its name.
 *
 * Args:
 *   call: The subagent call.
 *
 * Returns:
 *   The name, or "" when the call has none.
 */
export function subagentName(call: AgentToolCall): string {
  return field(call, "description") || field(call, "name") || call.reason?.trim() || "";
}

/**
 * Find the chat's subagent that an id or a name points to.
 *
 * Args:
 *   key: A call id, the host's agent id, or the agent's name.
 *   items: The chat's subagents, newest first.
 *
 * Returns:
 *   The subagent, or undefined.
 */
export function findSubagent(key: string, items: readonly SubagentItem[]): SubagentItem | undefined {
  if (!key) return undefined;
  return items.find(
    ({ call }) =>
      call.id === key ||
      field(call, "name") === key ||
      field(call, "description") === key ||
      /agentId: ([\w-]+)/.exec(resultText(call.payload?.result))?.[1] === key,
  );
}

/**
 * Name the agent a message goes to, as the chat names it.
 *
 * Args:
 *   to: The recipient as the call gives it, an id or a name.
 *   items: The chat's subagents.
 *
 * Returns:
 *   The subagent's name, or `to` when the chat does not know it.
 */
export function recipientName(to: string, items: readonly SubagentItem[]): string {
  const agent = findSubagent(to, items);
  return (agent && subagentName(agent.call)) || to;
}

function joined(report: AgentReport, item: SubagentItem | undefined): WaitedAgent {
  const own = item && subagentEnd(item.call).status;
  // "Lost" only says that this chat saw no end, so an end that the result tells wins over it.
  const ended = own === "lost" && report.state && report.state !== "running" ? report.state : own;
  // The agent can end after the wait, so its own end is the newer fact.
  const state = ended && ended !== "running" ? ended : (report.state ?? own ?? null);
  return {
    id: report.id,
    name: (item && subagentName(item.call)) || report.name,
    state,
    reason: item && state === own ? backgroundOf(item.call).reason : null,
    report: report.text || (item ? subagentReport(item.call) : ""),
    rest: report.rest,
  };
}

/**
 * Join what a wait or result call told with the chat's own subagents.
 *
 * Args:
 *   reports: The agents the call names.
 *   call: The wait or result call.
 *   items: The chat's subagents, newest first.
 *
 * Returns:
 *   The agents. A call that names none waits for the background agents that ran during it.
 */
export function waitedAgents(
  reports: readonly AgentReport[],
  call: AgentToolCall,
  items: readonly SubagentItem[],
): WaitedAgent[] {
  if (reports.length) {
    return reports.map((r) => joined(r, findSubagent(r.id, items) ?? findSubagent(r.name, items)));
  }
  return items
    .filter(({ call: agent }) => {
      if (agent.payload?.background !== true) return false;
      const { status, endedAt } = subagentEnd(agent);
      return (
        agent.startedAt <= (call.endedAt ?? Infinity) &&
        (status === "running" || (endedAt !== null && endedAt >= call.startedAt))
      );
    })
    .map((item) => joined({ id: item.call.id, name: "", state: null, text: "", rest: "" }, item))
    .reverse();
}
