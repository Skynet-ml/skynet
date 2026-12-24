import type { ShownBalance } from "@/features/billing";
import type { CliUsageReport } from "@/features/local-usage";
import type { CatalogModel } from "@/shared/types/api";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { PROVIDER_QUOTA_ERROR_CODE } from "../../../shared/ui/agent/capacity-retry.ts";

/** The provider ids whose plan use the usage report lists under another name. */
const USAGE_CLI: Record<string, string> = {
  "claude-code": "claude",
  "codex-cli": "codex",
  antigravity: "antigravity",
};

/** What the chat knows about the model that runs its turns and about who pays for it. */
export interface ReviewSource {
  /** The provider id of a Mac CLI model, else null. */
  cli: string | null;
  /** What that CLI model can do; undefined while its list loads. */
  capabilities: ReadonlySet<string> | undefined;
  /** The last usage report of the Mac's CLIs, or null. */
  cliUsage: CliUsageReport | null;
  /** The model's menu row; undefined while the catalog loads. */
  row: CatalogModel | undefined;
  balance: Pick<ShownBalance, "available" | "status" | "linkNeeded">;
  /** The saved key whose last turn ended because its budget is used up, or null. */
  spentKey: string | null;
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
    return !cliPlanUsedUp(source.cliUsage, cli, source.now);
  }
  if (!row) return true;
  if (row.byok_provider) return row.byok_provider !== source.spentKey;
  return !balance.linkNeeded && !(balance.available && balance.status === "empty");
}

/** Whether a limit of the CLI's plan was full at the last read and did not reset since then. */
function cliPlanUsedUp(report: CliUsageReport | null, cli: string, now: number): boolean {
  const quota =
    report?.clis.find((entry) => entry.cli === USAGE_CLI[cli])?.quota ??
    report?.providers?.find((entry) => entry.id === cli)?.quota;
  return (quota?.windows ?? []).some(
    (limit) => limit.used_percent >= 100 && limit.resets_at !== null && Date.parse(limit.resets_at) > now,
  );
}

/** The error on view, and the saved key that it marks as used up. */
export interface KeyBudget {
  code: string | null;
  spentKey: string | null;
}

/**
 * Follow the chat's error code. A turn that fails on a used-up key marks the
 * key of that turn; the mark stays until a later turn ends without that error.
 */
export function nextKeyBudget(
  before: KeyBudget,
  chat: { code: string | null; key: string | null; busy: boolean },
): KeyBudget {
  let spentKey = chat.busy ? before.spentKey : null;
  // A model picked after the error can run on another key, so only a new error reads the key.
  if (chat.code === PROVIDER_QUOTA_ERROR_CODE)
    spentKey = before.code === chat.code ? before.spentKey : chat.key;
  return before.code === chat.code && before.spentKey === spentKey ? before : { code: chat.code, spentKey };
}
