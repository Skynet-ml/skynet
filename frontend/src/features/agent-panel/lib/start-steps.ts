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
