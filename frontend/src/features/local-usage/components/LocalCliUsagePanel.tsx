"use client";

import { useState, type ReactNode } from "react";
import { motion, useReducedMotion } from "motion/react";

import type { CliProvider } from "@/features/billing";
import {
  CliAccountPicker,
  cliAccountName,
  cliAccountNumber,
  cliLabel,
  FIRST_ACCOUNT,
} from "@/features/local-runtime";
import { useSettingsActions } from "@/features/settings";
import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { DrawnCheck } from "@/shared/ui/icon-swap";
import { CliLogo } from "@/shared/ui/cli-logo";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { EmptyState } from "@/shared/ui/empty-state";
import {
  ArrowCounterClockwise,
  Coins,
  Crown,
  Envelope,
  Gauge,
  Gift,
  Warning,
} from "@/shared/ui/icons";
import { InfoRows } from "@/shared/ui/info-rows";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { ProgressBar } from "@/shared/ui/progress-bar";
import { RangePicker } from "@/shared/ui/range-picker";
// The bare package, not shared/ui/skeleton: the root layout already loads the bone
// styles and theme, and the stylesheet import would break the node tests of every
// module that imports the local-usage feature.
import Skeleton from "react-loading-skeleton";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { WaitProgress } from "@/shared/ui/wait-progress";
import {
  postCliReset,
  postProviderAllow,
  quotaStartedAt,
  useLocalCliUsage,
} from "../hooks/use-local-cli-usage";
import {
  CLI_QUOTA_WINDOWS,
  RESET_RESULT_KEYS,
  formatCount,
  formatCredits,
  formatPercent,
  formatReset,
  type CliAccountUsage,
  type CliCredits,
  type CliModelLimit,
  type CliQuotaWindow,
  type CliUsageEntry,
  type CliUsageReport,
  type CliQuotaWindowKey,
  type ProviderUsageEntry,
  type CliResetOutcome,
} from "../lib/cli-usage";
import {
  MAX_SPAN_DAYS,
  USAGE_PERIODS,
  useAccountTokenUsage,
  useCliTokenUsage,
  type UsagePeriod,
} from "../hooks/use-cli-token-usage";
import { updateId } from "../lib/cli-update";
import { providerUsage, type TokenReport } from "../lib/token-usage";
import { ink, PROVIDER_COLORS, type UsageProvider } from "../lib/usage-chart";
import { EmptyUsageBones } from "./EmptyUsageBones";
import { TokenUsageBlocks, TokenUsageSkeleton } from "./TokenUsage";

const CLI_ORDER: readonly CliProvider[] = ["claude", "codex", "antigravity"];

// Log-only CLIs keep this order in the dropdown; a provider not listed follows, by name.
const LOG_ONLY_ORDER = ["opencode", "muse", "grok"];

// Pi runs on the user's other plans, so its own row would say nothing new.
const NO_PLAN = new Set(["pi"]);

/** Sort log-only providers in a fixed order, so the dropdown does not reorder between periods. */
function byLogOnlyOrder(a: string, b: string): number {
  const rank = (provider: string) => {
    const index = LOG_ONLY_ORDER.indexOf(provider);
    return index === -1 ? LOG_ONLY_ORDER.length : index;
  };
  return rank(a) - rank(b) || a.localeCompare(b);
}

const WINDOW_KEYS: Record<CliQuotaWindowKey, MessageKey> = {
  "5h": "localUsage.window.5h",
  "7d": "localUsage.window.7d",
  month: "localUsage.window.month",
};

/** One limit as a bar: its name and reset time, the bar, and the percent used. */
function QuotaRow({
  label,
  quota,
  locale,
}: {
  label: string;
  quota: CliModelLimit | CliQuotaWindow;
  locale: string;
}) {
  const resets = quota.resets_at ? formatReset(quota.resets_at, locale) : null;
  const tone =
    quota.used_percent >= 100 ? "danger" : quota.used_percent >= 80 ? "warning" : "primary";
  return (
    <div className="grid grid-cols-[minmax(0,10rem)_1fr_auto] items-center gap-x-4 gap-y-1">
      <div className="min-w-0">
        <p className="truncate text-sm font-medium">{label}</p>
        {resets && (
          <p className="text-xs text-muted-foreground">
            {msg("localUsage.resets", { time: resets })}
          </p>
        )}
      </div>
      <ProgressBar value={quota.used_percent} tone={tone} aria-label={label} />
      <span className="text-sm tabular-nums text-muted-foreground">
        {msg("localUsage.used", { percent: formatPercent(quota.used_percent, locale) })}
      </span>
    </div>
  );
}

/** The quota rows' first-read placeholder: bones in the rows' own grid, so the rows take their place with no jump. */
function QuotaSkeleton({ cli }: { cli: CliProvider }) {
  const rows = useSkeletonRows(`usage:quota:${cli}`, 36, 2);
  return (
    <div role="status" className="flex flex-col gap-4">
      <span className="sr-only">{msg("localUsage.loading")}</span>
      {rows === 0 && (
        <EmptyUsageBones
          title={msg("localUsage.noWindowsTitle")}
          description={msg("localUsage.noWindows", { cli: cliLabel(cli) })}
        />
      )}
      {Array.from({ length: rows }, (_, row) => (
        <div
          key={row}
          aria-hidden="true"
          className="grid grid-cols-[minmax(0,10rem)_1fr_auto] items-center gap-x-4 gap-y-1"
        >
          {/* The line boxes of the name (text-sm) and the reset time (text-xs). */}
          <div className="min-w-0">
            <div className="flex h-5 items-center">
              <Skeleton width={96} height={14} />
            </div>
            <div className="flex h-4 items-center">
              <Skeleton width={72} height={12} />
            </div>
          </div>
          <Skeleton height={6} borderRadius={999} containerClassName="flex h-1.5" />
          <Skeleton width={56} height={14} />
        </div>
      ))}
    </div>
  );
}

/** One titled block of the card, under a rule, so every CLI shows the same sections. */
function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-3 border-t border-border/40 pt-4">
      <SettingsHeading>{title}</SettingsHeading>
      {children}
    </section>
  );
}

/** The round icon well that starts each credits row, so the rows read as one set. */
function IconWell({ children }: { children: ReactNode }) {
  return (
    <span
      aria-hidden="true"
      className="flex size-9 shrink-0 items-center justify-center rounded-full bg-muted text-muted-foreground"
    >
      {children}
    </span>
  );
}

/** Codex's credit balance and its limit resets, with a button that uses one reset. */
function CodexCredits({
  credits,
  locale,
  onReset,
}: {
  credits: CliCredits;
  locale: string;
  onReset?: () => Promise<CliResetOutcome>;
}) {
  const [confirming, setConfirming] = useState(false);
  const [pending, setPending] = useState(false);
  const [outcome, setOutcome] = useState<CliResetOutcome | null>(null);
  const count = credits.resets_available ?? 0;
  const success = outcome === "reset" || outcome === "alreadyRedeemed";

  const redeem = async () => {
    if (!onReset) return;
    setPending(true);
    const next = await onReset().catch((): CliResetOutcome => "error");
    setPending(false);
    setConfirming(false);
    setOutcome(next);
  };

  return (
    <div className="flex flex-col gap-3">
      {credits.balance != null && (
        <div className="flex items-center gap-3">
          <IconWell>
            <Coins className="size-[18px]" />
          </IconWell>
          <div className="min-w-0 flex-1">
            <p className="text-sm font-medium">{msg("localUsage.creditsLeft")}</p>
            <p className="text-xs text-muted-foreground">{msg("localUsage.creditsNote")}</p>
          </div>
          <span className="text-sm tabular-nums text-muted-foreground">
            {formatCredits(credits.balance, locale)}
          </span>
        </div>
      )}
      {count > 0 && (
        <div className="flex items-center gap-3">
          <IconWell>
            <Gift className="size-[18px]" />
          </IconWell>
          <div className="min-w-0 flex-1">
            <p className="text-sm font-medium">
              {msg("localUsage.reset.count", { count: formatCount(count, locale) })}
            </p>
            <p className="text-xs text-muted-foreground">{msg("localUsage.reset.note")}</p>
          </div>
          {onReset && (
            <Button
              size="icon-sm"
              variant="ghost"
              className="text-muted-foreground hover:text-foreground"
              aria-label={msg("localUsage.reset.use")}
              onClick={() => {
                setOutcome(null);
                setConfirming(true);
              }}
            >
              <ArrowCounterClockwise
                className="rtl:-scale-x-100 group-hover/btn:-rotate-[60deg]"
                aria-hidden="true"
              />
            </Button>
          )}
        </div>
      )}
      <p aria-live="polite" className="empty:hidden">
        {outcome && (
          <span
            className={cn(
              "flex items-center gap-1.5 text-sm",
              success
                ? "text-[var(--status-success)]"
                : outcome === "error"
                  ? "text-[var(--status-failed)]"
                  : "text-muted-foreground",
            )}
          >
            {success ? (
              <DrawnCheck className="size-4 shrink-0" />
            ) : outcome === "error" ? (
              <Warning className="size-4 shrink-0" aria-hidden="true" />
            ) : null}
            {msg(RESET_RESULT_KEYS[outcome], { cli: cliLabel("codex") })}
          </span>
        )}
      </p>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={msg("localUsage.reset.confirmTitle")}
        description={msg("localUsage.reset.confirmBody")}
        confirmLabel={msg("localUsage.reset.use")}
        cancelLabel={msg("localUsage.reset.keep")}
        onConfirm={() => void redeem()}
        pending={pending}
      />
    </div>
  );
}

/** The limits of one CLI: a bar for each usage window and model limit, then Codex's credits. */
function CliQuota({
  entry,
  locale,
  opens,
  onCodexReset,
}: {
  entry: CliUsageEntry;
  locale: string;
  /** The next visit starts on this account, so its rows give the next bones. */
  opens: boolean;
  onCodexReset?: () => Promise<CliResetOutcome>;
}) {
  const name = cliLabel(entry.cli);
  const { quota } = entry;
  const windows = CLI_QUOTA_WINDOWS.flatMap((window) =>
    quota.windows.filter((item) => item.window === window),
  );
  const models = quota.models ?? [];
  const credits = entry.cli === "codex" ? (quota.credits ?? null) : null;
  useRememberedCount(
    `usage:quota:${entry.cli}`,
    // Credits with no limit still fill a row, so that answer is not the empty state.
    opens && quota.status === "ok" ? windows.length + models.length || (credits ? 1 : 0) : null,
  );
  return (
    <div className="flex flex-col gap-4">
      {quota.status === "loading" && <QuotaSkeleton cli={entry.cli} />}
      {quota.status === "unavailable" && (
        <InlineErrorRow message={msg("localUsage.unavailable", { cli: name })} />
      )}
      {quota.status === "unknown" && (
        <p className="text-sm text-muted-foreground">{msg("localUsage.unknown", { cli: name })}</p>
      )}
      {quota.status === "ok" &&
        windows.length === 0 &&
        (models.length === 0 && !credits ? (
          <EmptyState
            icon={Gauge}
            iconWrap="tile"
            title={msg("localUsage.noWindowsTitle")}
            description={msg("localUsage.noWindows", { cli: name })}
          />
        ) : (
          <p className="text-sm text-muted-foreground">
            {msg("localUsage.noWindows", { cli: name })}
          </p>
        ))}
      {quota.status === "ok" &&
        windows.map((item) => (
          <QuotaRow
            key={item.window}
            label={msg(WINDOW_KEYS[item.window])}
            quota={item}
            locale={locale}
          />
        ))}
      {models.map((model) => (
        <QuotaRow key={model.name} label={model.name} quota={model} locale={locale} />
      ))}
      {credits && (
        <Section title={msg("localUsage.extras")}>
          <CodexCredits credits={credits} locale={locale} onReset={onCodexReset} />
        </Section>
      )}
    </div>
  );
}

/** Every account of a CLI in the order of the settings: the usage report keeps the CLI's own account apart. */
function allAccounts(
  entry: CliUsageEntry | undefined,
  added?: ProviderUsageEntry | null,
): Array<Pick<CliAccountUsage, "id" | "name"> & { quota?: CliAccountUsage["quota"] }> {
  if (added?.accounts?.length) return added.accounts;
  const accounts = [
    { id: FIRST_ACCOUNT, name: entry?.account_name ?? "", quota: entry?.quota },
    ...(entry?.accounts ?? []),
  ];
  const order = entry?.order ?? [];
  const place = (id: string) => (order.includes(id) ? order.indexOf(id) : order.length);
  return accounts.sort((a, b) => place(a.id) - place(b.id));
}

/** The accounts to choose from: the signed-in ones. With none, all of them, so the sign-in row still shows. */
function accountChoices(accounts: ReturnType<typeof allAccounts>) {
  const signedIn = accounts.filter((item) => item.quota?.status !== "reconnect");
  return signedIn.length > 0 ? signedIn : accounts;
}

/**
 * The plan use of a provider the user added: its limit bars, a button that allows the read of
 * its stored key, or a note that it has no plan use to show.
 */
function ProviderQuotaView({
  entry,
  locale,
  onAllow,
}: {
  entry: ProviderUsageEntry;
  locale: string;
  onAllow?: (id: string) => Promise<boolean>;
}) {
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);
  const { quota, name } = entry;
  const windows = CLI_QUOTA_WINDOWS.flatMap((window) =>
    quota.windows.filter((item) => item.window === window),
  );
  const models = quota.models ?? [];
  const allow = async () => {
    if (!onAllow) return;
    setPending(true);
    setFailed(false);
    const ok = await onAllow(entry.id).catch(() => false);
    setFailed(!ok);
    setPending(false);
  };
  return (
    <div className="flex flex-col gap-4">
      {quota.status === "needs_access" && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="min-w-0 flex-1 text-sm text-muted-foreground">
            {msg("localUsage.allowAccessNote", { cli: name })}
          </p>
          {onAllow && (
            <Button size="sm" variant="outline" onClick={() => void allow()} disabled={pending}>
              {msg("localUsage.allowAccess")}
            </Button>
          )}
        </div>
      )}
      {failed && <InlineErrorRow message={msg("localUsage.allowFailed")} />}
      {quota.status === "none" && (
        <EmptyState
          icon={Gauge}
          iconWrap="tile"
          title={msg("localUsage.noData")}
          description={msg("localUsage.noDataBody", { cli: name })}
        />
      )}
      {quota.status === "unavailable" && (
        <InlineErrorRow message={msg("localUsage.unavailable", { cli: name })} />
      )}
      {quota.status === "ok" && windows.length === 0 && models.length === 0 && (
        <EmptyState
          icon={Gauge}
          iconWrap="tile"
          title={msg("localUsage.noWindowsTitle")}
          description={msg("localUsage.noWindows", { cli: name })}
        />
      )}
      {quota.status === "ok" &&
        windows.map((item) => (
          <QuotaRow
            key={item.window}
            label={msg(WINDOW_KEYS[item.window])}
            quota={item}
            locale={locale}
          />
        ))}
      {quota.status === "ok" &&
        models.map((model) => (
          <QuotaRow key={model.name} label={model.name} quota={model} locale={locale} />
        ))}
    </div>
  );
}

// Brand names, not words, so they stay the same in every language.
const TOKEN_ONLY_NAMES: Record<string, string> = {
  pi: "Pi",
  opencode: "OpenCode",
  muse: "Muse",
  grok: "Grok",
};

/** Whether the token report's provider is one of the CLIs that Skynet signs in and reads limits for. */
function isCli(provider: string): provider is CliProvider {
  return (CLI_ORDER as readonly string[]).includes(provider);
}

/** The display name of a CLI that the token report names. */
function providerName(provider: string): string {
  return isCli(provider) ? cliLabel(provider) : (TOKEN_ONLY_NAMES[provider] ?? provider);
}

/** The color of a CLI on its bars and charts; a CLI that T3 Code does not know gets the ink color. */
function providerColor(provider: string): string {
  return provider in PROVIDER_COLORS ? PROVIDER_COLORS[provider as UsageProvider] : ink(100);
}

/** The local token report and its period, for the cost and token part under the limits. */
export interface TokenUsageState {
  report: TokenReport | null;
  loading: boolean;
  failed: boolean;
  /** The progress of a read that takes long. */
  wait?: Wait | null;
  days: UsagePeriod | "custom";
  /** The period of the report on screen, which can be older than `days`. */
  reportDays: UsagePeriod | "custom" | null;
  customFrom: string | null;
  customTo: string | null;
  onDays: (days: UsagePeriod) => void;
  onCustom: (from: string | null, to: string | null) => void;
}

/** The period calendar and the cost and token blocks of the selected CLI. */
function TokenParts({
  provider,
  name,
  tokens,
  locale,
  firstAccount,
}: {
  provider: string;
  /** The added provider's own name; absent uses the token report's name for `provider`. */
  name?: string;
  tokens: TokenUsageState;
  locale: string;
  /** The next visit starts on this account. */
  firstAccount: boolean;
}) {
  const { report } = tokens;
  const malformed = (report?.sources ?? [])
    .filter((item) => item.provider === provider)
    .reduce((sum, item) => sum + item.malformed_records, 0);
  const usage = report && providerUsage(report, provider);
  const layoutKey = `usage:models:${provider}`;
  // A new visit starts on the stored period, and a custom range is not stored.
  const opens =
    firstAccount && tokens.reportDays === tokens.days && tokens.days !== "custom";
  useRememberedCount(
    layoutKey,
    report && !tokens.loading && opens ? (usage?.models.length ?? 0) : null,
  );
  const models = useSkeletonRows(layoutKey, 37, 3);
  // An empty box would still add the column gap. A half-set range keeps its picker, so the user can end it.
  if (!report && !tokens.loading && !tokens.failed && tokens.days !== "custom") return null;
  return (
    <div className="flex flex-col gap-4" data-usage-tokens={provider}>
      <RangePicker
        range={tokens.days === "custom" ? "custom" : String(tokens.days)}
        customFrom={tokens.customFrom}
        customTo={tokens.customTo}
        // The picker shows `today - days` as the first day. A period of N days starts N - 1 days
        // back (today included); the past 24 hours start yesterday.
        presets={USAGE_PERIODS.map((days) => ({
          value: String(days),
          label: msg(`localUsage.period.${days}`),
          days: days === 1 ? 1 : days - 1,
        }))}
        maxSpanDays={MAX_SPAN_DAYS}
        onPreset={(value) => tokens.onDays(Number(value) as UsagePeriod)}
        onCustom={tokens.onCustom}
      />
      {tokens.failed && !tokens.loading && (
        <InlineErrorRow message={msg("localUsage.tokens.loadFailed")} />
      )}
      {report?.pricing.status === "unavailable" && (
        <p className="text-xs text-muted-foreground">{msg("localUsage.pricesOffline")}</p>
      )}
      {malformed > 0 && (
        <p className="text-xs text-muted-foreground">
          {msg("localUsage.malformed", { count: malformed })}
        </p>
      )}
      {(report || tokens.loading) && (
        <div className="relative">
          {report ? (
            <TokenUsageBlocks
              usage={usage}
              report={report}
              color={providerColor(provider)}
              name={name ?? providerName(provider)}
              locale={locale}
              loading={tokens.loading}
            />
          ) : (
            <TokenUsageSkeleton
              label={msg("localUsage.tokens.loading")}
              name={name ?? providerName(provider)}
              models={models}
            />
          )}
          <WaitProgress
            floating
            wait={tokens.wait ?? null}
            label={msg("localUsage.tokens.loading")}
          />
        </div>
      )}
    </div>
  );
}

/**
 * The panel body for a loaded or failed report: one dropdown picks the CLI, and the screen shows its
 * limits and, under them, its cost and tokens. Split out so tests render it without fetching.
 */
export function LocalCliUsageView({
  report,
  loading,
  fresh = true,
  failed,
  tokens,
  defaultCli = "claude",
  onCodexReset,
  onAllowUsage,
  onOpenCli,
}: {
  report: CliUsageReport | null;
  loading: boolean;
  /** A read of this mount answered. The stored report before it has no emails and plans. */
  fresh?: boolean;
  failed: boolean;
  /** The local cost and token report; absent shows only the limits. */
  tokens?: TokenUsageState;
  defaultCli?: CliProvider;
  /** Uses one free Codex limit reset; absent hides the button. */
  onCodexReset?: () => Promise<CliResetOutcome>;
  /** Allow the read of an added provider's stored key, then read the usage again; absent hides the button. */
  onAllowUsage?: (id: string) => Promise<boolean>;
  /** Opens the settings of a signed-out CLI, where the user signs in; absent hides the button. */
  onOpenCli?: (cli: CliProvider) => void;
}) {
  const locale = getActiveIntlLocale();
  const reduce = useReducedMotion();
  const [selected, setSelected] = useState<string>(defaultCli);
  // Only what this screen shows. The account that a CLI uses is set in the CLI providers settings.
  const [picked, setPicked] = useState<Record<string, string>>({});
  // Every provider the user added gets an item: its plan use where a reader exists, and its cost and tokens.
  const providers = report?.providers ?? [];
  const covered = new Set(providers.flatMap((item) => (item.usage_key ? [item.usage_key] : [])));
  // A CLI that Skynet reads only from its local logs, and that no added provider covers, shows only cost and tokens.
  const extra = tokens?.report
    ? [...new Set(tokens.report.buckets.map((bucket) => bucket.provider))]
        .filter((provider) => !isCli(provider) && !covered.has(provider) && !NO_PLAN.has(provider))
        .sort(byLogOnlyOrder)
    : [];
  // An item that the new read or period no longer has falls back, so the screen is never empty.
  const providerEntry = providers.find((item) => item.id === selected) ?? null;
  const shown =
    isCli(selected) || extra.includes(selected) || providerEntry ? selected : defaultCli;
  const cli = isCli(shown) ? shown : null;
  const added = cli ? null : providerEntry;
  const entry = cli ? report?.clis.find((item) => item.cli === cli) : undefined;
  const accounts = allAccounts(entry, added);
  const choices = accountChoices(accounts);
  const current = choices.find((item) => item.id === picked[shown]) ?? choices[0]!;
  const firstAccount = current.id === choices[0]!.id;
  const shownEntry = entry && current.quota ? { ...entry, quota: current.quota } : undefined;
  const account = current.quota?.status === "reconnect" ? null : current.quota?.account;
  const usageKey = cli ?? added?.usage_key;
  const accountTokens = useAccountTokenUsage(
    usageKey && accounts.length > 1 ? { cli: usageKey, id: current.id } : null,
    tokens,
  );
  const quotaStart = cli ? quotaStartedAt(cli, current.id) : undefined;
  const quotaWait = useWait({
    key: `usage:quota:${cli}`,
    subject: current.id,
    startedAt: quotaStart,
    active: cli !== null && (report ? current.quota?.status === "loading" : loading),
    // Only an answer with limits tells how long a read takes, and only when its start is known.
    failed: current.quota?.status !== "ok" || quotaStart === undefined,
  });
  // The first answer of a mount can still carry the stored limits, which have no account.
  const accountPending = current.quota
    ? current.quota.status === "loading" ||
      (current.quota.status === "ok" &&
        !account &&
        ((!fresh && !failed) || current.quota.refreshing === true))
    : loading;
  // A failed read has no account, but the app can know the email from an earlier one.
  const email = account?.email || current.name;
  const accountValue = (value: string | null | undefined, dir: "ltr" | "auto") => {
    if (accountPending && !value) return { value: <Skeleton width={96} height={14} /> };
    return value ? { value, dir, truncate: true } : { value: msg("localUsage.valueUnknown") };
  };
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-2">
        <CliAccountPicker
          value={shown}
          account={current.id}
          onChange={(id, next) => {
            setSelected(id);
            if (next) setPicked((before) => ({ ...before, [id]: next }));
          }}
          options={[
            ...CLI_ORDER.map((value) => {
              const row = report?.clis.find((item) => item.cli === value);
              const all = allAccounts(row);
              return {
                id: value as string,
                name: cliLabel(value),
                logo: <CliLogo cli={value} size={20} />,
                state:
                  all.every((item) => item.quota?.status === "reconnect")
                    ? { tone: "paused" as const, text: msg("local_providers.wizard.step.sign_in") }
                    : undefined,
                accounts: accountChoices(all).map((item) => ({
                  id: item.id,
                  name: cliAccountName(item, all),
                  short: cliAccountNumber(item, all),
                  plan: item.quota?.status === "reconnect" ? null : item.quota?.account?.plan,
                })),
              };
            }),
            ...providers.map((item) => ({
              id: item.id,
              name: item.name,
              logo: <ProviderLogo slug={item.id} size={20} />,
              accounts: item.accounts?.map((row) => ({
                id: row.id,
                name: cliAccountName(row, item.accounts!),
                short: cliAccountNumber(row, item.accounts!),
              })),
            })),
            ...extra.map((provider) => ({
              id: provider,
              name: providerName(provider),
              logo: (
                <ProviderLogo slug={provider === "grok" ? "acp:grok-build" : provider} size={20} />
              ),
            })),
          ]}
        />
        {/* A signed-out CLI has no account; its sign-in row shows below. */}
        {cli && (current.quota || loading) && current.quota?.status !== "reconnect" && (
          <InfoRows
            className="gap-y-2 pt-1 text-sm"
            rows={[
              { icon: Envelope, label: msg("localUsage.account"), ...accountValue(email, "ltr") },
              {
                icon: Crown,
                label: msg("localUsage.plan"),
                ...accountValue(account?.plan, "auto"),
              },
            ]}
          />
        )}
      </div>
      <div className="flex flex-col gap-4">
        {cli && (
          <div className="relative">
            <motion.div
              layout={reduce ? false : "size"}
              transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
              className="overflow-hidden"
            >
              {failed && <InlineErrorRow message={msg("localUsage.loadFailed")} />}
              {!report && loading && <QuotaSkeleton cli={cli} />}
              {/* Each body fades in on its own; an exit animation would hold the next body back. */}
              {shownEntry && (
                <div
                  key={`usage-${shownEntry.cli}-${current.id}`}
                  className="animate-in fade-in duration-150 motion-reduce:animate-none"
                >
                  {shownEntry.quota.status === "reconnect" ? (
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <p className="min-w-0 flex-1 text-sm text-muted-foreground">
                        {msg("localUsage.signedOut", { cli: cliLabel(cli) })}
                      </p>
                      {onOpenCli && (
                        <Button size="sm" variant="outline" onClick={() => onOpenCli(cli)}>
                          {msg("localUsage.openCliSettings")}
                        </Button>
                      )}
                    </div>
                  ) : (
                    <CliQuota
                      entry={shownEntry}
                      locale={locale}
                      opens={firstAccount}
                      // The reset works on the CLI's own account only.
                      onCodexReset={current.id === FIRST_ACCOUNT ? onCodexReset : undefined}
                    />
                  )}
                </div>
              )}
            </motion.div>
            {/* Outside the box above, which clips. */}
            <WaitProgress floating wait={quotaWait} label={msg("localUsage.loading")} />
          </div>
        )}
        {/* The limits of an added provider come from the sign-in of its first account. */}
        {added && current.id === FIRST_ACCOUNT && (
          <div
            key={`provider-${added.id}`}
            className="flex flex-col gap-4 animate-in fade-in duration-150 motion-reduce:animate-none"
          >
            <ProviderQuotaView entry={added} locale={locale} onAllow={onAllowUsage} />
          </div>
        )}
        {tokens && (
          <TokenParts
            provider={added ? (added.usage_key ?? added.id) : shown}
            name={added?.name}
            tokens={usageKey && accounts.length > 1 ? { ...tokens, ...accountTokens } : tokens}
            locale={locale}
            firstAccount={firstAccount}
          />
        )}
      </div>
    </div>
  );
}

/** How much of the local CLI subscriptions the user used. Renders nothing outside local mode. */
export function LocalCliUsagePanel() {
  const { report, loading, fresh, failed, reload } = useLocalCliUsage();
  const tokenUsage = useCliTokenUsage();
  const { openTo } = useSettingsActions();
  if (!isLocalMode()) return null;
  const onCodexReset = async () => {
    const outcome = await postCliReset("codex");
    reload();
    return outcome;
  };
  const onAllowUsage = async (id: string) => {
    const ok = await postProviderAllow(id);
    if (ok) reload();
    return ok;
  };
  return (
    <LocalCliUsageView
      report={report}
      tokens={{
        report: tokenUsage.report,
        loading: tokenUsage.loading,
        failed: tokenUsage.failed,
        wait: tokenUsage.wait,
        days: tokenUsage.days,
        reportDays: tokenUsage.reportDays,
        customFrom: tokenUsage.customFrom,
        customTo: tokenUsage.customTo,
        onDays: tokenUsage.setDays,
        onCustom: tokenUsage.setCustom,
      }}
      loading={loading}
      fresh={fresh}
      failed={failed}
      onCodexReset={onCodexReset}
      onAllowUsage={onAllowUsage}
      onOpenCli={(cli) => openTo("clis", updateId(cli))}
    />
  );
}
