/** Work that goes on after its turn ended: a command, a subagent or another long tool call. */
import type { ChatStreamEvents } from "./chat-stream.ts";
import { DateTime, pendingBackgroundTurnItems, type T3Projection, type T3TurnItem } from "./t3.ts";

type BackgroundEnd = ChatStreamEvents["background_end"];
type Run = T3Projection["runs"][number];

/** The calls of a turn that ends now and that go on without it. */
export function leftRunning(projection: Pick<T3Projection, "turnItems" | "runs">, run: Run): ReadonlySet<string> {
  const { turnItems, runs } = projection;
  return new Set(pendingBackgroundTurnItems({ turnItems: turnItems.filter((item) => item.runId === run.id), runs }).map((item) => item.id));
}

/** True for a finished call that outlived its turn, so a chat opened later shows it as the live chat did. */
export function outlivedItsTurn(item: T3TurnItem, run: Run | undefined): boolean {
  if (item.type !== "command_execution" && item.type !== "dynamic_tool" && item.type !== "subagent") return false;
  if (!item.completedAt || !run?.completedAt || run.status === "rolled_back") return false;
  return DateTime.toEpochMillis(item.completedAt) > DateTime.toEpochMillis(run.completedAt);
}

const ENDS = { completed: "completed", failed: "failed", cancelled: "cancelled", interrupted: "cancelled" } as const;

export function backgroundEnd(item: T3TurnItem, result: unknown): BackgroundEnd | undefined {
  const end = ENDS[item.status as keyof typeof ENDS];
  if (!end) return undefined;
  const text = typeof result === "string" && result ? result : undefined;
  return {
    id: item.id,
    backgroundEnd: end,
    ...(item.completedAt ? { backgroundEndedAt: DateTime.toEpochMillis(item.completedAt) } : {}),
    ...(item.type === "command_execution" && item.exitCode !== undefined ? { backgroundExitCode: item.exitCode } : {}),
    ...(text ? (item.type === "subagent" ? { backgroundReport: text } : { backgroundOutput: text }) : {}),
  };
}
