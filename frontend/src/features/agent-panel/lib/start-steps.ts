import type { StartStep, StartStepId, StartStepState } from "@/shared/ui/agent/types";

const IDS: readonly string[] = [
  "repository",
  "setup",
  "sandbox",
  "agent",
  "traffic",
  "traffic_unknown",
];
const STATES: readonly string[] = ["waiting", "active", "done", "skipped", "failed"];

/**
 * Read the steps of a sandbox start from their stream event.
 *
 * Args:
 *   value: The event's `steps`.
 *
 * Returns:
 *   The steps this version knows, in the order the server sent them.
 */
export function parseStartSteps(value: unknown): StartStep[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((item: unknown) => {
    if (typeof item !== "object" || item === null) return [];
    const raw = item as Record<string, unknown>;
    if (!IDS.includes(String(raw.id)) || !STATES.includes(String(raw.state))) return [];
    return [
      {
        id: raw.id as StartStepId,
        state: raw.state as StartStepState,
        ...(raw.new === true ? { fresh: true } : {}),
        ...(raw.saved_copy === true ? { savedCopy: true } : {}),
        ...(typeof raw.problem === "string" && raw.problem ? { problem: raw.problem } : {}),
      },
    ];
  });
}

/**
 * Give each step the time at which it began.
 *
 * Args:
 *   steps: The steps that just came.
 *   before: The steps shown until now.
 *   now: The time for a step that begins now; null when a replay brings the steps, as they began earlier.
 *
 * Returns:
 *   The steps, each with its start when this device saw it.
 */
export function withStarts(
  steps: readonly StartStep[],
  before: readonly StartStep[] | undefined,
  now: number | null,
): StartStep[] {
  return steps.map((step) => {
    const old = before?.find((item) => item.id === step.id);
    const begins = step.state === "active" && old?.state !== "active";
    const startedAt = begins ? (now ?? undefined) : old?.startedAt;
    return startedAt === undefined ? step : { ...step, startedAt };
  });
}
