/** Shape of `GET /optimizations/{id}/usage`, the run page's Usage and cost tab. */

type UsageRole =
  | "task"
  | "reflection"
  | "proposer"
  | "scorer"
  | "sandbox"
  | "setup"
  | "rounding"
  | "other";

/** How a row was paid: through Skynet, by the owner's CLI subscription (local build), or on the owner's own key. */
type UsageBilling = "skynet" | "subscription" | "own_key";

/** One row of `GET /optimizations/{id}/usage`. */
export interface RunUsageRow {
  role: UsageRole | string;
  model: string | null;
  stage: string | null;
  candidate: string | null;
  // What an engine that makes several sorts of model calls used this one for (ShinkaEvolve).
  kind?: string | null;
  billing: UsageBilling | string;
  charged_cents: number;
  // What a subscription row's tokens would cost at API rates; display only, never billed.
  api_rate_cents?: number | null;
  // What the owner's provider reported for an own-key row, never a Skynet charge; null when a call reported none.
  // Absent for a reader who does not own the run.
  own_key_cost_cents?: number | null;
  calls: number;
  // Own-key calls that recorded no tokens, so the row's token counts are only a part.
  calls_without_usage?: number;
  input_tokens: number;
  output_tokens: number;
  // Parts of input_tokens read from or written to the provider's prompt cache; null when no call recorded a split.
  cached_input_tokens?: number | null;
  cache_write_tokens?: number | null;
  // What the cache saved, net of the write premium, so it can be negative; display only,
  // null when no call recorded a split or no cache-read price is known.
  cache_savings_cents?: number | null;
  latency_ms_total: number;
  latency_calls: number;
  pending_calls: number;
}

export interface RunUsage {
  rows: RunUsageRow[];
  settling: boolean;
  proposer: boolean;
  /** Whether any model of the run used the owner's own key. */
  own_key: boolean;
}
