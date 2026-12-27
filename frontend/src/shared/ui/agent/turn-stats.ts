import type { TurnAccount, TurnStats } from "./types";

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function str(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

function parseAccount(raw: unknown): TurnAccount | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (r.kind !== "managed" && r.kind !== "own_key" && r.kind !== "cli") return null;
  return {
    kind: r.kind,
    provider: str(r.provider),
    id: str(r.id),
    label: str(r.label),
    name: str(r.name),
    email: str(r.email),
    plan: str(r.plan),
  };
}

/** Read the `stats` block of a `done` event or a persisted turn. */
export function parseTurnStats(raw: unknown): TurnStats | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const compactionCents = num(r.compaction_cents);
  const finalAnswerAt = num(r.final_answer_at);
  return {
    inputTokens: num(r.input_tokens),
    cachedInputTokens: num(r.cached_input_tokens),
    outputTokens: num(r.output_tokens),
    reasoningTokens: num(r.reasoning_tokens),
    replyOutputTokens: num(r.reply_output_tokens),
    cents: num(r.cents),
    ownKeyUsd: num(r.own_key_usd),
    account: parseAccount(r.account),
    ...(typeof r.cost_partial === "boolean" ? { costPartial: r.cost_partial } : {}),
    ...(r.private === true ? { private: true } : {}),
    durationMs: num(r.duration_ms),
    ttftMs: num(r.ttft_ms),
    ...(compactionCents !== null ? { compactionCents } : {}),
    ...(finalAnswerAt !== null ? { finalAnswerAt } : {}),
  };
}

/** The whole cost of a turn in dollars, or null when a part of it is unknown. */
export function turnCostUsd(stats: TurnStats | null | undefined): number | null {
  if (!stats || stats.costPartial) return null;
  // Before `costPartial`, an own-key turn stored 0 cents and not that its cost was unknown.
  if (stats.costPartial === undefined && !stats.cents) return null;
  if (stats.cents == null && stats.ownKeyUsd == null) return null;
  return (stats.cents ?? 0) / 100 + (stats.ownKeyUsd ?? 0);
}

// A generation window shorter than this is dominated by timing jitter (e.g.
// the whole reply arrives in one burst right after the first token), so the
// rate falls back to the full request time instead of reporting an absurd
// figure like thousands of tokens per second.
const MIN_GENERATION_MS = 1000;

/**
 * Output tokens per second for a turn, or null when it can't be computed.
 *
 * Uses the generation window (total time minus time to first token) when it
 * is long enough to be meaningful, otherwise the total time.
 */
export function outputTokensPerSecond(
  stats:
    | Pick<TurnStats, "outputTokens" | "replyOutputTokens" | "durationMs" | "ttftMs">
    | null
    | undefined,
): number | null {
  // Side calls such as thinking labels ran beside the reply, not in its window.
  const tokens = stats?.replyOutputTokens ?? stats?.outputTokens;
  if (!tokens || !stats?.durationMs || stats.durationMs <= 0) return null;
  const generationMs = stats.durationMs - (stats.ttftMs ?? 0);
  const windowMs = generationMs >= MIN_GENERATION_MS ? generationMs : stats.durationMs;
  return tokens / (windowMs / 1000);
}
