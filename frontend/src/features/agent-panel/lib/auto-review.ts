import type { ShownBalance } from "@/features/billing";
import type { CliUsageReport } from "@/features/local-usage";
import type { CatalogModel } from "@/shared/types/api";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { FIRST_ACCOUNT } from "../../local-runtime/lib/cli-accounts.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { PROVIDER_QUOTA_ERROR_CODE } from "../../../shared/ui/agent/capacity-retry.ts";

/** The provider ids whose plan use the usage report lists under another name. */
const USAGE_CLI: Record<string, string> = {
  "claude-code": "claude",
  "codex-cli": "codex",
  antigravity: "antigravity",
  "acp:factory-droid": "droid",
};

/** What the chat knows about the model that runs its turns and about who pays for it. */
export interface ReviewSource {
  /** The provider id of a Mac CLI model, else null. */
  cli: string | null;
  /** The account of that CLI that the next message uses, or null when it is not known. */
  account: string | null;
  /** What that CLI model can do; undefined while its list loads. */
  capabilities: ReadonlySet<string> | undefined;
  /** The last usage report of the Mac's CLIs, or null. */
  cliUsage: CliUsageReport | null;
  /** The model's menu row; undefined while the catalog loads. */
  row: CatalogModel | undefined;
  balance: Pick<ShownBalance, "available" | "status" | "linkNeeded">;
  /** Whether the saved key that pays for the model has a used-up budget. */
  keySpent: boolean;
  /** The current time in epoch milliseconds. */
  now: number;
}

/**
 * Whether the chat can offer Auto-review: the model's CLI has a review of its
 * own, and the source that pays has budget left. An unknown state counts as
 * yes, because the server asks the user about each call it cannot review.
 */
export function autoReviewAvailable(source: ReviewSource): boolean {
  const { cli, row, balance } = source;
  if (cli !== null) {
    if (source.capabilities && !source.capabilities.has("auto_review")) return false;
    return !cliPlanUsedUp(source.cliUsage, cli, source.account, source.now);
  }
  if (!row) return true;
  if (row.byok_provider) return !source.keySpent;
  return !balance.linkNeeded && !(balance.available && balance.status === "empty");
}

/** Whether a limit of the account's plan was full at the last read and did not reset since then. */
function cliPlanUsedUp(
  report: CliUsageReport | null,
  cli: string,
  account: string | null,
  now: number,
): boolean {
  const entry = report?.clis.find((item) => item.cli === USAGE_CLI[cli]);
  const quota =
    account === FIRST_ACCOUNT
      ? (entry?.quota ?? report?.providers?.find((item) => item.id === cli)?.quota)
      : entry?.accounts?.find((item) => item.id === account)?.quota;
  return (quota?.windows ?? []).some(
    (limit) => limit.used_percent >= 100 && limit.resets_at !== null && Date.parse(limit.resets_at) > now,
  );
}

/**
 * Name the saved key behind a model row, or null when no saved key pays. The
 * Mac's Web side and Local side can each hold a key of the same provider.
 */
export function savedKeyOf(row: CatalogModel | undefined, side: string | undefined): string | null {
  return row?.byok_provider ? `${side ?? "web"}:${row.byok_provider}` : null;
}

/** The saved keys with a used-up budget. Each failure makes a new mark, so marks can be told apart. */
export type SpentKeys = ReadonlyMap<string, symbol>;

/**
 * The marks after a turn on `key` ended with `code`, or null when it ended
 * well. Only a good end proves that a key has budget again, and only for the
 * mark in `atStart`, the marks when that turn started: a newer mark comes from
 * a later failure of another turn.
 */
export function spentKeysAfterTurn(
  spent: SpentKeys,
  key: string | null,
  code: string | null,
  atStart: SpentKeys,
): SpentKeys {
  if (key === null) return spent;
  if (code === PROVIDER_QUOTA_ERROR_CODE) return new Map(spent).set(key, Symbol(key));
  if (code !== null || !spent.has(key) || spent.get(key) !== atStart.get(key)) return spent;
  const next = new Map(spent);
  next.delete(key);
  return next;
}
