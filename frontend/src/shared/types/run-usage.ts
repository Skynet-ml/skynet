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

/**
 * How a row was paid: through Skynet, or by the owner's CLI subscription (local build). The app
 * does not track usage paid on the owner's own key (SKY-1362).
 */
type UsageBilling = "skynet" | "subscription";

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
  calls: number;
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
