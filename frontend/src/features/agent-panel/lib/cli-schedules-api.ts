/*
 * The prompts that a local chat's Claude Code will send itself. They live in
 * the CLI, not among Skynet's schedules, and the CLI cancels them only together.
 */

import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";

export interface CliSchedule {
  id: string;
  prompt: string;
  /** Seconds since the epoch; null for a prompt that repeats. */
  fires_at: number | null;
  recurring: boolean;
  /** The rule in the CLI's own words. */
  schedule: string;
}

const url = (conversationId: string) =>
  `${getRuntimeEnv().apiUrl}/optimizations/generalist-agent/cli-schedules?conversation_id=${encodeURIComponent(conversationId)}`;

/** The chat's scheduled prompts, or null while a turn runs, when the server cannot read them. */
export async function readCliSchedules(conversationId: string): Promise<CliSchedule[] | null> {
  const res = await fetchWithAuthRetry(url(conversationId), { method: "GET" });
  if (!res.ok) throw new Error(String(res.status));
  return ((await res.json()) as { prompts: CliSchedule[] | null }).prompts;
}

/** Cancel all of them, which also ends the CLI's other background work. False while a turn runs. */
export async function stopCliSchedules(conversationId: string): Promise<boolean> {
  const res = await fetchWithAuthRetry(url(conversationId), { method: "DELETE" });
  if (res.status === 409) return false;
  if (!res.ok) throw new Error("");
  return true;
}
