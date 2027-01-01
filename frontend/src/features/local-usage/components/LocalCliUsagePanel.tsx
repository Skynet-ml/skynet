"use client";

import { useRef, useState, type ReactNode } from "react";
import { motion, useReducedMotion } from "motion/react";

import type { UsageCli } from "@/shared/lib/cli-providers";
import {
  CliAccountPicker,
  cliAccountName,
  cliAccountNumber,
  cliLabel,
  FIRST_ACCOUNT,
} from "@/features/local-runtime";
import { useSettingsActions } from "@/features/settings";
import { useCommandKey } from "@/shared/hooks/use-command-key";
import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { DrawnCheck } from "@/shared/ui/icon-swap";
import { CliLogo } from "@/shared/ui/cli-logo";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { limitPercent } from "@/shared/lib/usage-limit";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { EmptyState } from "@/shared/ui/empty-state";
import {
  ArrowCounterClockwise,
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
  allowEngineUsage,
  postProviderAllow,
  quotaStartedAt,
  redeemReset,
  useLocalCliUsage,
} from "../hooks/use-local-cli-usage";
import {
  CLI_QUOTA_WINDOWS,
  RESET_KIND_KEYS,
  RESET_REASON_KEYS,
  RESET_RESULT_KEYS,
  formatBalance,
  formatCount,
  formatPercent,
  formatReset,
  formatTimeLeft,
  type CliAccountUsage,
  type CliCredits,
  type CliModelLimit,
  type CliQuotaWindow,
  type CliUsageEntry,
  type CliUsageReport,
  type CliQuotaWindowKey,
  type ProviderBalance,
  type ProviderQuota,
  type ProviderUsageEntry,
  type CliResetOption,
  type CliResetResult,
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
import { CliUpdateControls } from "./CliUpdateControls";
import { EmptyUsageBones } from "./EmptyUsageBones";
import { HostNotice } from "./HostNotice";
import { OwnPrices } from "./OwnPrices";
import { TokenUsageBlocks, TokenUsageSkeleton } from "./TokenUsage";

const CLI_ORDER: readonly UsageCli[] = ["claude", "codex", "antigravity", "droid"];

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

const LIMIT_KEYS: Partial<Record<string, MessageKey>> = {
  "Monthly spend": "localUsage.limit.monthly_spend",
  "Monthly credit limit": "localUsage.limit.monthly_credits",
  "Monthly chat": "localUsage.limit.monthly_chat",
};

const GROUP_LIMIT_KEYS = {
  session: "localUsage.limit.session",
  weekly: "localUsage.limit.weekly",
  monthly: "localUsage.limit.monthly",
} as const satisfies Record<string, MessageKey>;

/** Translate the words of a limit's name; model names, such as "Opus", stay as they are. */
function limitLabel(name: string): string {
  const key = LIMIT_KEYS[name];
  if (key) return msg(key);
  const [, group, window] = /^(.+) (session|weekly|monthly)$/.exec(name) ?? [];
  if (!group) return name;
  return msg(GROUP_LIMIT_KEYS[window as keyof typeof GROUP_LIMIT_KEYS], { name: group });
}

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
  const { usageLimitsAs } = useDevicePrefs();
  const percent = limitPercent(quota.used_percent, usageLimitsAs);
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
      <ProgressBar value={percent} tone={tone} aria-label={label} />
      <span className="text-sm tabular-nums text-muted-foreground">
        {msg(usageLimitsAs === "left" ? "localUsage.left" : "localUsage.used", {
          percent: formatPercent(percent, locale),
        })}
      </span>
    </div>
  );
}

/** The quota rows' first-read placeholder: bones in the rows' own grid, so the rows take their place with no jump. */
function QuotaSkeleton({ id, name }: { id: string; name: string }) {
  const rows = useSkeletonRows(`usage:quota:${id}`, 36, 2);
  return (
    <div role="status" className="flex flex-col gap-4">
      <span className="sr-only">{msg("localUsage.loading")}</span>
      {rows === 0 && (
        <EmptyUsageBones
          title={msg("localUsage.noWindowsTitle")}
          description={msg("localUsage.noWindows", { cli: name })}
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
          <Skeleton height={6} borderRadius={0} containerClassName="flex h-1.5" />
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

/** The square icon well that starts each reset row, so the rows read as one set. */
function IconWell({ children }: { children: ReactNode }) {
  return (
    <span
      aria-hidden="true"
      className="flex size-9 shrink-0 items-center justify-center bg-muted text-muted-foreground"
    >
      {children}
    </span>
  );
}

/** The limit resets of one account, with a button that uses one. Codex has one row; Claude has one for each kind. */
function LimitResets({
  name,
  credits,
  locale,
  onReset,
}: {
  name: string;
  credits: CliCredits | null;
  locale: string;
  onReset?: (credit?: string) => Promise<CliResetResult>;
}) {
  const [picked, setPicked] = useState<CliResetOption | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [pending, setPending] = useState(false);
  const [result, setResult] = useState<CliResetResult | null>(null);
  // Two fast clicks can both come before the disabled button shows, and a reset cannot be undone.
  const sent = useRef(false);
  const count = credits?.resets_available ?? 0;
  const expires = (iso: string | null | undefined, key: MessageKey) => {
    const duration = iso ? formatTimeLeft(iso, locale) : null;
    return duration && msg(key, { duration });
  };
  const rows = count
    ? (credits?.options?.map((option) => ({
        option,
        title: msg(RESET_KIND_KEYS[option.kind].label),
        note: [
          msg("localUsage.reset.count", { count: formatCount(option.count, locale) }),
          expires(option.expires_at, "localUsage.reset.expires"),
        ]
          .filter(Boolean)
          .join(" · "),
      })) ?? [
        {
          option: null,
          title: msg("localUsage.reset.count", { count: formatCount(count, locale) }),
          note: [
            msg("localUsage.reset.note"),
            expires(credits?.resets_expire_at, "localUsage.reset.nextExpires"),
          ]
            .filter(Boolean)
            .join(" "),
        },
      ])
    : [];
  // The result stays after the last reset is used, when no row is left.
  if (rows.length === 0 && !result) return null;

  const redeem = async () => {
    if (!onReset || sent.current) return;
    sent.current = true;
    setPending(true);
    const next = await onReset(picked?.id).catch((): CliResetResult => ({ outcome: "error" }));
    sent.current = false;
    setPending(false);
    setConfirming(false);
    setResult(next);
  };
  const success = result?.outcome === "reset" && !result.reason;
  const warned = result?.outcome === "error" || result?.reason != null;

  return (
    <Section title={msg("localUsage.extras")}>
      {rows.map(({ option, title, note }) => (
        <div key={option?.id ?? "all"} className="flex items-center gap-3">
          <IconWell>
            <Gift className="size-[18px]" />
          </IconWell>
          <div className="min-w-0 flex-1">
            <p className="text-sm font-medium">{title}</p>
            <p className="text-xs text-muted-foreground">{note}</p>
          </div>
          {onReset && (
            <Button
              size="icon-sm"
              variant="ghost"
              className="text-muted-foreground hover:text-foreground"
              aria-label={
                option ? `${msg("localUsage.reset.use")}: ${title}` : msg("localUsage.reset.use")
              }
              disabled={pending}
              onClick={() => {
                setResult(null);
                setPicked(option);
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
      ))}
      <p aria-live="polite" className="empty:hidden">
        {result && (
          <span
            className={cn(
              "flex items-center gap-1.5 text-sm",
              success
                ? "text-[var(--status-success)]"
                : warned
                  ? "text-[var(--status-failed)]"
                  : "text-muted-foreground",
            )}
          >
            {success ? (
              <DrawnCheck className="size-4 shrink-0" />
            ) : warned ? (
              <Warning className="size-4 shrink-0" aria-hidden="true" />
            ) : null}
            {msg(result.reason ? RESET_REASON_KEYS[result.reason] : RESET_RESULT_KEYS[result.outcome], {
              cli: name,
            })}
          </span>
        )}
      </p>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={msg("localUsage.reset.confirmTitle")}
        description={
          picked
            ? msg("localUsage.reset.confirmOption", {
                reset: msg(RESET_KIND_KEYS[picked.kind].label),
                effect: msg(RESET_KIND_KEYS[picked.kind].note),
              })
            : msg("localUsage.reset.confirmBody")
        }
        confirmLabel={msg("localUsage.reset.use")}
        cancelLabel={msg("localUsage.reset.keep")}
        onConfirm={() => void redeem()}
        pending={pending}
      />
    </Section>
  );
}

/** A state that needs one step from the user: what is missing, and the button that does the step. */
function ActionRow({
  text,
  label,
  onClick,
  disabled,
}: {
  text: string;
  label: string;
  onClick?: () => void;
  disabled?: boolean;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <p className="min-w-0 flex-1 text-sm text-muted-foreground">{text}</p>
      {onClick && (
        <Button size="sm" variant="outline" onClick={onClick} disabled={disabled}>
          {label}
        </Button>
      )}
    </div>
  );
}

/** The credit or money that is left, in the grid of the limit bars. */
function BalanceRow({ balance, locale }: { balance: ProviderBalance; locale: string }) {
  return (
    <div className="grid grid-cols-[1fr_auto] items-center gap-x-4 gap-y-1">
      <div className="min-w-0">
        <p className="truncate text-sm font-medium">
          {msg(balance.unit === "usd" ? "dashboard.workspace.balance.title" : "localUsage.creditsLeft")}
        </p>
        {balance.as_of && (
          <time dateTime={balance.as_of} className="block text-xs text-muted-foreground">
            {new Date(balance.as_of).toLocaleDateString(locale, { dateStyle: "medium" })}
          </time>
        )}
      </div>
      <span className="text-sm tabular-nums text-muted-foreground">
        {formatBalance(balance, locale)}
      </span>
    </div>
  );
}

/** What the plan use of any CLI can hold; a built-in CLI and an added provider each fill a part. */
type PlanQuota = {
  status: CliUsageEntry["quota"]["status"] | ProviderQuota["status"];
  windows: CliQuotaWindow[];
  models?: CliModelLimit[] | null;
  credits?: CliCredits | null;
  balance?: ProviderBalance | null;
  partial?: ProviderQuota["partial"];
  engine_access?: true;
};

/**
 * The plan use of one account, the same for every CLI: a step or a problem first, then a bar for
 * each limit, then the balance and the limit resets. The step can stand above numbers when only a
 * part of the plan use is missing.
 */
function PlanUsage({
  id,
  name,
  quota,
  renewsSignIn,
  locale,
  opens,
  onReset,
  onAllow,
  onOpenCli,
}: {
  id: string;
  name: string;
  quota: PlanQuota;
  /** Only the CLI itself can renew its sign-in, and it does so when it starts. */
  renewsSignIn?: boolean;
  locale: string;
  /** The next visit starts on this account, so its rows give the next bones. */
  opens: boolean;
  onReset?: (credit?: string) => Promise<CliResetResult>;
  onAllow?: (id: string) => Promise<boolean>;
  onOpenCli?: (id: string) => void;
}) {
  const [pending, setPending] = useState(false);
  const [allowFailed, setAllowFailed] = useState(false);
  const ok = quota.status === "ok";
  const notice = ok ? quota.partial : quota.status;
  const windows = ok
    ? CLI_QUOTA_WINDOWS.flatMap((window) => quota.windows.filter((item) => item.window === window))
    : [];
  const models = quota.models ?? [];
  const balance = ok ? quota.balance : null;
  const hasResets = (quota.credits?.resets_available ?? 0) > 0;
  const empty =
    (ok || quota.status === "none") && windows.length === 0 && models.length === 0 && !balance;
  useRememberedCount(
    `usage:quota:${id}`,
    // Resets with no limit still fill a row, so that answer is not the empty state.
    opens && ok ? windows.length + models.length || (hasResets ? 1 : 0) : null,
  );
  const allow = async () => {
    if (!onAllow) return;
    setPending(true);
    setAllowFailed(false);
    const allowed = await onAllow(id).catch(() => false);
    setAllowFailed(!allowed);
    setPending(false);
  };
  return (
    <div className="flex flex-col gap-4">
      {notice === "loading" && <QuotaSkeleton id={id} name={name} />}
      {notice === "needs_access" && (
        <ActionRow
          text={msg("localUsage.allowAccessNote", { cli: name })}
          label={msg("localUsage.allowAccess")}
          onClick={onAllow && (() => void allow())}
          disabled={pending}
        />
      )}
      {allowFailed && <InlineErrorRow message={msg("localUsage.allowFailed")} />}
      {notice === "reconnect" && (
        <ActionRow
          text={msg("localUsage.signedOut", { cli: name })}
          label={msg("localUsage.openCliSettings")}
          onClick={onOpenCli && (() => onOpenCli(id))}
        />
      )}
      {notice === "unavailable" && (
        <InlineErrorRow
          message={msg(renewsSignIn ? "localUsage.openOnce" : "localUsage.unavailable", {
            cli: name,
          })}
        />
      )}
      {notice === "unknown" && (
        <p className="text-sm text-muted-foreground">{msg("localUsage.unknown", { cli: name })}</p>
      )}
      {empty &&
        (!hasResets ? (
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
      {windows.map((item) => (
        <QuotaRow
          key={item.window}
          label={msg(WINDOW_KEYS[item.window])}
          quota={item}
          locale={locale}
        />
      ))}
      {models.map((model) => (
        <QuotaRow key={model.name} label={limitLabel(model.name)} quota={model} locale={locale} />
      ))}
      {balance && <BalanceRow balance={balance} locale={locale} />}
      <LimitResets
        name={name}
        credits={quota.credits ?? null}
        locale={locale}
        onReset={onReset}
      />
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

// Brand names, not words, so they stay the same in every language.
const TOKEN_ONLY_NAMES: Record<string, string> = {
  pi: "Pi",
  opencode: "OpenCode",
  muse: "Muse",
  grok: "Grok Build",
};

/** Whether the token report's provider is one of the CLIs that Skynet signs in and reads limits for. */
function isCli(provider: string): provider is UsageCli {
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
  useCommandKey("usage.period.day", () => tokens.onDays(1), true, true);
  useCommandKey("usage.period.week", () => tokens.onDays(7), true, true);
  useCommandKey("usage.period.month", () => tokens.onDays(30), true, true);
  useCommandKey("usage.period.quarter", () => tokens.onDays(90), true, true);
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
  onReset,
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
  defaultCli?: UsageCli;
  /** Uses one free limit reset of an account; absent hides the buttons. */
  onReset?: (cli: UsageCli, account: string, credit?: string, engine?: boolean) => Promise<CliResetResult>;
  /**
   * Allow the read of an added provider's stored key, or with `engine` the local chat engine's read of an account,
   * then read the usage again; absent hides the button.
   */
  onAllowUsage?: (id: string, account?: string, engine?: boolean) => Promise<boolean>;
  /** Opens the settings of a signed-out CLI, where the user signs in; absent hides the button. */
  onOpenCli?: (id: string) => void;
}) {
  const locale = getActiveIntlLocale();
  const reduce = useReducedMotion();
  const [selected, setSelected] = useState<string>(defaultCli);
  // Only what this screen shows. The account that a CLI uses is set in the CLI providers settings.
  const [picked, setPicked] = useState<Record<string, string>>({});
  // Every provider the user added gets an item: its plan use where a reader exists, and its cost and tokens.
  const providers = report?.providers ?? [];
  // Droid is optional, so it gets an item only when the report has it.
  const clis = CLI_ORDER.filter(
    (value) => value !== "droid" || report?.clis.some((item) => item.cli === value),
  );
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
    clis.some((value) => value === selected) || extra.includes(selected) || providerEntry
      ? selected
      : defaultCli;
  const cli = isCli(shown) ? shown : null;
  const added = cli ? null : providerEntry;
  const entry = cli ? report?.clis.find((item) => item.cli === cli) : undefined;
  const accounts = allAccounts(entry, added);
  const choices = accountChoices(accounts);
  const current = choices.find((item) => item.id === picked[shown]) ?? choices[0]!;
  const firstAccount = current.id === choices[0]!.id;
  const shownEntry = entry && current.quota ? { ...entry, quota: current.quota } : undefined;
  const account = current.quota?.status === "reconnect" ? null : current.quota?.account;
  // Droid keeps no token log that the app reads, so it shows only its limits.
  const cliTokens = cli === "droid" ? undefined : tokens;
  const usageKey = cli ?? added?.usage_key;
  const accountTokens = useAccountTokenUsage(
    usageKey && accounts.length > 1 ? { cli: usageKey, id: current.id } : null,
    cliTokens,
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
  const accountPending = added
    ? false
    : current.quota
    ? current.quota.status === "loading" ||
      (current.quota.status === "ok" &&
        !account &&
        ((!fresh && !failed) || current.quota.refreshing === true))
    : loading;
  const signedOut =
    (added && current.id === FIRST_ACCOUNT ? added.quota : current.quota)?.status === "reconnect";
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
            ...clis.map((value) => {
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
              state:
                item.quota.status === "reconnect"
                  ? { tone: "paused" as const, text: msg("local_providers.wizard.step.sign_in") }
                  : undefined,
              accounts: item.accounts?.map((row) => ({
                id: row.id,
                name: cliAccountName(row, item.accounts!),
                short: cliAccountNumber(row, item.accounts!),
              })),
            })),
            ...extra.map((provider) => ({
              id: provider,
              name: providerName(provider),
              logo: <ProviderLogo slug={updateId(provider)} size={20} />,
            })),
          ]}
        />
        {/* A signed-out CLI has no account; its sign-in row shows below. */}
        {(added || (cli && (current.quota || loading))) && !quotaWait && !signedOut && (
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
        {(cli || added) && (
          // Two slow reads show one loader: the longer one, of the tokens below.
          <div className={cn("relative", quotaWait && cliTokens?.wait && "hidden")}>
            <motion.div
              layout={reduce ? false : "size"}
              transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
              className="overflow-hidden"
            >
              {failed && <InlineErrorRow message={msg("localUsage.loadFailed")} />}
              {cli && !report && loading && <QuotaSkeleton id={cli} name={cliLabel(cli)} />}
              {/* Each body fades in on its own; an exit animation would hold the next body back. */}
              {(shownEntry || added) && (
                <div
                  key={`usage-${shown}-${current.id}`}
                  className="animate-in fade-in duration-150 motion-reduce:animate-none"
                >
                  {shownEntry ? (
                    <PlanUsage
                      id={shownEntry.cli}
                      name={cliLabel(shownEntry.cli)}
                      quota={shownEntry.quota}
                      renewsSignIn={shownEntry.cli === "droid"}
                      locale={locale}
                      opens={firstAccount}
                      // Skynet's own Codex reset works on the CLI's own account only.
                      onReset={
                        onReset &&
                        (cli === "claude" ||
                          current.id === FIRST_ACCOUNT ||
                          shownEntry.quota.credits?.engine)
                          ? (credit) =>
                              onReset(
                                shownEntry.cli,
                                current.id,
                                credit,
                                shownEntry.quota.credits?.engine,
                              )
                          : undefined
                      }
                      onAllow={onAllowUsage && ((id) => onAllowUsage(id, current.id, true))}
                      onOpenCli={onOpenCli}
                    />
                  ) : added && current.id === FIRST_ACCOUNT ? (
                    <PlanUsage
                      id={added.id}
                      name={added.name}
                      quota={added.quota}
                      renewsSignIn={added.renews_sign_in}
                      locale={locale}
                      opens={false}
                      onAllow={
                        onAllowUsage &&
                        ((id) => onAllowUsage(id, current.id, added.quota.engine_access))
                      }
                      onOpenCli={onOpenCli}
                    />
                  ) : (
                    // The limits of an added provider come from the sign-in of its first account.
                    <p className="text-sm text-muted-foreground">
                      {msg("localUsage.firstAccountOnly", { cli: added?.name ?? "" })}
                    </p>
                  )}
                </div>
              )}
            </motion.div>
            {/* Outside the box above, which clips. */}
            <WaitProgress floating wait={quotaWait} label={msg("localUsage.loading")} />
          </div>
        )}
        {cliTokens && (
          <TokenParts
            provider={added ? (added.usage_key ?? added.id) : shown}
            name={added?.name}
            tokens={usageKey && accounts.length > 1 ? { ...cliTokens, ...accountTokens } : cliTokens}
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
  const onReset = async (cli: UsageCli, account: string, credit?: string, engine?: boolean) => {
    const result = await redeemReset(cli, account, credit, engine);
    reload();
    return result;
  };
  const onAllowUsage = async (id: string, account = FIRST_ACCOUNT, engine = false) => {
    const ok = await (engine ? allowEngineUsage(updateId(id), account) : postProviderAllow(id));
    if (ok) reload();
    return ok;
  };
  return (
    <div className="flex flex-col gap-4">
      <HostNotice />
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
        onReset={onReset}
        onAllowUsage={onAllowUsage}
        onOpenCli={(cli) => openTo("clis", updateId(cli))}
      />
      <OwnPrices onChanged={tokenUsage.reload} />
      <CliUpdateControls />
    </div>
  );
}
