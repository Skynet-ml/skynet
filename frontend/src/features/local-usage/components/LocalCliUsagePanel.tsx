"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ComponentType, type ReactNode } from "react";
import { motion, useReducedMotion } from "motion/react";

import type { CliProvider } from "@/features/billing";
import { cliAccountName, cliLabel, ProviderSignIn, tellAccountsChanged } from "@/features/local-runtime";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { CliLogo } from "@/shared/ui/cli-logo";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { EmptyState } from "@/shared/ui/empty-state";
import {
  ArrowCounterClockwise,
  Check,
  Coins,
  Gauge,
  Gift,
  SignIn,
  SignOut,
  Warning,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { ProgressBar } from "@/shared/ui/progress-bar";
import { RangePicker } from "@/shared/ui/range-picker";
import { Segmented } from "@/shared/ui/segmented";
// The bare package, not shared/ui/skeleton: the root layout already loads the bone
// styles and theme, and the stylesheet import would break the node tests of every
// module that imports the local-usage feature.
import Skeleton from "react-loading-skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { SettingsHeading } from "@/shared/ui/settings-row";
import {
  holdAutoConnect,
  RUNNING_STEPS,
  SETUP_CLIS,
  loadLoginFolders,
  postCliLogout,
  postCliReset,
  postProviderAllow,
  readSetups,
  subscribeSetups,
  useLocalCliUsage,
  type CliSetup,
  setUpClis,
} from "../hooks/use-local-cli-usage";
import {
  CLI_QUOTA_WINDOWS,
  RESET_RESULT_KEYS,
  formatCount,
  formatCredits,
  formatPercent,
  formatReset,
  afterSignOut,
  markSignedOut,
  signInFrom,
  signInPollActive,
  SIGN_IN_POLL_MS,
  type CliAccountUsage,
  type CliCredits,
  type CliModelLimit,
  type CliQuotaWindow,
  type CliLogoutStatus,
  type CliSignIn,
  type CliUsageEntry,
  type CliUsageReport,
  type CliQuotaWindowKey,
  type ProviderUsageEntry,
  type CliResetOutcome,
} from "../lib/cli-usage";
import {
  readFailedLogouts,
  readLogouts,
  setFailedLogout,
  setRunningLogout,
  subscribeLogouts,
} from "../lib/logout-store";
import { readUpdates, refreshUpdates, subscribeUpdates } from "../lib/update-store";
import {
  MAX_SPAN_DAYS,
  USAGE_PERIODS,
  useCliTokenUsage,
  type UsagePeriod,
} from "../hooks/use-cli-token-usage";
import { providerUsage, type TokenReport } from "../lib/token-usage";
import { ink, PROVIDER_COLORS, type UsageProvider } from "../lib/usage-chart";
import { AccountInfo } from "./AccountInfo";
import { CliTerminal, setupStatusKey } from "./CliTerminal";
import { useCliUpdate } from "./CliUpdate";
import { TokenUsageBlocks, TokenUsageSkeleton } from "./TokenUsage";

const CLI_ORDER: readonly CliProvider[] = ["claude", "codex", "antigravity"];

const PANEL_ID = "local-cli-usage-panel";
// Log-only CLIs keep this order in the switcher; a provider not listed follows, by name.
const LOG_ONLY_ORDER = ["pi", "opencode", "muse", "grok"];

/** Sort log-only providers in a fixed order, so the switcher does not reorder between periods. */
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

// The backend refreshes an expired sign-in itself; this command is only for a CLI that is signed out.
const LOGIN_COMMAND: Record<CliProvider, string> = {
  claude: "claude auth login",
  codex: "codex login",
  antigravity: "agy",
};

// Shown only when the in-app sign-out fails. agy has no sign-out command; its TUI signs out.
const LOGOUT_COMMAND: Record<CliProvider, string | null> = {
  claude: "claude auth logout",
  codex: "codex logout",
  antigravity: null,
};

// After a setup signs a CLI in, the panel reads usage fast for this long, until the read shows the account.
const READY_POLL_SECONDS = 60;

/** An icon button whose tooltip and accessible name say the sign-in or sign-out action. */
function AccessButton({
  icon: Icon,
  label,
  onClick,
  disabled,
}: {
  icon: ComponentType<{ className?: string; "aria-hidden"?: "true" }>;
  label: string;
  onClick: () => void;
  disabled: boolean;
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          size="icon-sm"
          variant="plain"
          aria-label={label}
          onClick={onClick}
          disabled={disabled}
        >
          <Icon className="size-4 group-hover/btn:scale-110" aria-hidden="true" />
        </Button>
      </TooltipTrigger>
      <TooltipContent side="top" dir={getActiveDir()}>
        {label}
      </TooltipContent>
    </Tooltip>
  );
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
function QuotaSkeleton({ cli }: { cli: string }) {
  const rows = useSkeletonRows(`usage:quota:${cli}`, 34, 2);
  return (
    <div role="status" className="flex flex-col gap-4">
      <span className="sr-only">{msg("localUsage.loading")}</span>
      {Array.from({ length: rows }, (_, row) => (
        <div
          key={row}
          aria-hidden="true"
          className="grid grid-cols-[minmax(0,10rem)_1fr_auto] items-center gap-x-4 gap-y-1"
        >
          <div className="flex min-w-0 flex-col gap-1">
            <Skeleton width="70%" height={14} />
            <Skeleton width="50%" height={12} />
          </div>
          <Skeleton height={6} borderRadius={999} />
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
          <span className="text-sm tabular-nums text-muted-foreground">{formatCredits(credits.balance, locale)}</span>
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
            <p className="text-xs text-muted-foreground">
              {msg("localUsage.reset.note")}
            </p>
          </div>
          {onReset && (
            <Button
              size="icon-sm"
              variant="plain"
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
              success ? "text-[var(--success)]" : outcome === "error" ? "text-[var(--warning)]" : "text-muted-foreground",
            )}
          >
            {success ? (
              <Check className="size-4 shrink-0" aria-hidden="true" />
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

/**
 * Sign-out for one CLI: an icon button for its section header, and the notes for its section.
 *
 * Args:
 *   cli: The CLI of the section; null for a log-only CLI, which has no sign-in.
 *   signedIn: Whether that CLI reports a signed-in account.
 *   enabled: False when the CLI status is unknown, which shows neither part.
 *   connect: The card connects a signed-out CLI in the app; false shows the terminal command instead.
 *   onSignOut: Signs the CLI out; absent hides the sign-out button.
 *
 * Returns:
 *   The button and the notes, each null when there is nothing to show.
 */
function useCliAccess(
  cli: CliProvider | null,
  signedIn: boolean,
  enabled: boolean,
  connect: boolean,
  onSignOut?: (cli: CliProvider) => Promise<CliLogoutStatus>,
): { button: ReactNode; notes: ReactNode; pending: boolean } {
  // A request keeps its own CLI busy until it ends.
  const [busy, setBusy] = useState<ReadonlySet<CliProvider>>(() => new Set());
  // A logout outlives this component, so a panel that opens again during it reads the shared store.
  const logouts = useSyncExternalStore(subscribeLogouts, readLogouts, readLogouts);
  const loggingOut = cli !== null && logouts.has(cli);
  const pending = loggingOut || (cli !== null && busy.has(cli));
  const [ownSignOutFailed, setSignOutFailed] = useState(false);
  // The failure note also outlives this component, so a panel that opens again after the logout shows it.
  const failedLogouts = useSyncExternalStore(
    subscribeLogouts,
    readFailedLogouts,
    readFailedLogouts,
  );
  const sharedSignOutFailed = cli !== null && failedLogouts.has(cli);
  const signOutFailed = ownSignOutFailed || sharedSignOutFailed;
  // A request that ends after the account state changes must not write its own result there, also when the
  // state comes back before it ends. So each reset counts, not the account text.
  const [shown, setShown] = useState(0);
  // Notes about an old account state must not carry over, not even for one frame.
  const account = `${cli}:${signedIn}`;
  const [shownAccount, setShownAccount] = useState(account);
  // A sign-out shows on the click and comes back if the logout fails. That change is the request's own,
  // so it keeps the request's result.
  const ownChange = pending && shownAccount.startsWith(`${cli}:`);
  if (shownAccount !== account && !ownChange) {
    setShownAccount(account);
    setShown((n) => n + 1);
    setSignOutFailed(false);
  }
  // A CLI that is signed out for real needs no note about an old failed sign-out.
  useEffect(() => {
    if (cli && !signedIn && !loggingOut) setFailedLogout(cli, false);
  }, [cli, signedIn, loggingOut]);
  // The shared note shows also when the logout fails after the user comes back to the tab, because the
  // failure puts the CLI back to signed in. It goes when the user leaves the tab, so it does not stay forever.
  const lastCli = useRef(cli);
  useEffect(() => {
    if (lastCli.current && lastCli.current !== cli) setFailedLogout(lastCli.current, false);
    lastCli.current = cli;
  }, [cli]);
  const liveShown = useRef(shown);
  useEffect(() => {
    liveShown.current = shown;
  }, [shown]);
  if (!enabled || cli === null) return { button: null, notes: null, pending };
  const name = cliLabel(cli);
  if (!signedIn && !connect) {
    return {
      button: null,
      notes: (
        <p className="flex items-start gap-1.5 text-sm text-[var(--warning)]">
          <Warning className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          {msg("localUsage.reconnect", { cli: name, command: LOGIN_COMMAND[cli] })}
        </p>
      ),
      pending,
    };
  }
  const track = async <T,>(request: () => Promise<T>): Promise<T> => {
    setBusy((current) => new Set(current).add(cli));
    try {
      return await request();
    } finally {
      setBusy((current) => {
        const next = new Set(current);
        next.delete(cli);
        return next;
      });
    }
  };
  const signOut = async () => {
    if (!onSignOut) return;
    const started = shown;
    setSignOutFailed(false);
    const status = await track(() => onSignOut(cli).catch((): CliLogoutStatus => "error"));
    if (liveShown.current !== started) return;
    setSignOutFailed(status !== "signed_out");
  };
  const button = signedIn && onSignOut && (
    <AccessButton icon={SignOut} label={msg("localUsage.signOut")} onClick={() => void signOut()} disabled={pending} />
  );
  // A signed-out CLI's card is the connect terminal, which says it is signed out.
  const notes = (
    <>
      <p aria-live="polite" className="text-xs text-muted-foreground empty:hidden">
        {signedIn &&
          signOutFailed &&
          (LOGOUT_COMMAND[cli]
            ? msg("localUsage.signOutFailed", { command: LOGOUT_COMMAND[cli] })
            : msg("localUsage.signOutFailedTui", { cli: name, command: LOGIN_COMMAND[cli] }))}
      </p>
    </>
  );
  return { button, notes, pending };
}

/** The limits of one CLI: a bar for each usage window and model limit, then Codex's credits. */
function CliQuota({
  entry,
  locale,
  onCodexReset,
  access,
}: {
  entry: CliUsageEntry;
  locale: string;
  onCodexReset?: () => Promise<CliResetOutcome>;
  access: ReactNode;
}) {
  const name = cliLabel(entry.cli);
  const { quota } = entry;
  const windows = CLI_QUOTA_WINDOWS.flatMap((window) => quota.windows.filter((item) => item.window === window));
  const models = quota.models ?? [];
  const credits = entry.cli === "codex" ? (quota.credits ?? null) : null;
  useRememberedCount(
    `usage:quota:${entry.cli}`,
    quota.status === "ok" ? windows.length + models.length : null,
  );
  return (
    <div className="flex flex-col gap-4">
      {access}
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

/** The limits of one account that the user added, under its name. Its sign-in is in the Providers settings. */
function AddedAccountQuota({ entry, account, locale }: { entry: CliUsageEntry; account: CliAccountUsage; locale: string }) {
  return (
    <Section title={account.name}>
      {account.quota.status === "reconnect" ? (
        <p className="text-sm text-muted-foreground">{msg("localUsage.signedOut", { cli: cliLabel(entry.cli) })}</p>
      ) : (
        <CliQuota entry={{ ...entry, quota: account.quota }} locale={locale} access={null} />
      )}
    </Section>
  );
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
  const windows = CLI_QUOTA_WINDOWS.flatMap((window) => quota.windows.filter((item) => item.window === window));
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
          <QuotaRow key={item.window} label={msg(WINDOW_KEYS[item.window])} quota={item} locale={locale} />
        ))}
      {quota.status === "ok" &&
        models.map((model) => <QuotaRow key={model.name} label={model.name} quota={model} locale={locale} />)}
    </div>
  );
}

type CliState = "busy" | "ok" | "off" | null;

/** The short state of one CLI for its section header: a setup that runs, signed in, or in need of a connect. */
function cliState(setup: CliSetup, entry: CliUsageEntry | undefined): CliState {
  if (RUNNING_STEPS.has(setup.step)) return "busy";
  if (entry?.quota.status === "ok") return "ok";
  if (setup.step === "failed" || entry?.quota.status === "reconnect") return "off";
  if (setup.folder === "not_installed" || setup.folder === "signed_out") return "off";
  return null;
}

/**
 * Whether the card shows the connect terminal in place of the usage: a setup
 * runs or failed, a setup ended but the usage read does not show it yet, or
 * the CLI is signed out or not installed.
 */
export function showsConnect(setup: CliSetup, entry: CliUsageEntry | undefined): boolean {
  if (RUNNING_STEPS.has(setup.step) || setup.step === "failed") return true;
  if (entry?.quota.status === "ok") return false;
  // A signed-in CLI whose usage cannot be read (Claude Code with a setup-token) still leaves the terminal.
  if (setup.step === "done") return !entry || entry.quota.status === "reconnect";
  if (entry?.quota.status === "reconnect") return true;
  return setup.folder === "not_installed" || setup.folder === "signed_out";
}

/**
 * The section's state mark: a spinner while a setup runs, else a dot in the state's color.
 * A signed-in dot sends out a slow ring, so the section reads as live; a dot that needs a
 * connect stays still. Both settle in with a short spring. Only transform and opacity move.
 */
function StateMark({ state }: { state: CliState }) {
  const reduceMotion = useReducedMotion();
  if (state === "busy") return <Spinner size="xs" className="text-current" />;
  if (state === null) return null;
  const tone = state === "ok" ? "bg-[var(--success)]" : "bg-[var(--warning)]";
  return (
    <span aria-hidden="true" className="relative inline-flex size-2 shrink-0">
      {state === "ok" && !reduceMotion && (
        <motion.span
          className={cn("absolute inset-0 rounded-full", tone)}
          initial={{ scale: 1, opacity: 0.5 }}
          animate={{ scale: 2.6, opacity: 0 }}
          transition={{ duration: 2.2, ease: "easeOut", repeat: Infinity, repeatDelay: 1.4 }}
        />
      )}
      <motion.span
        key={state}
        className={cn("relative size-2 rounded-full", tone)}
        initial={reduceMotion ? false : { scale: 0.3, opacity: 0 }}
        animate={{ scale: 1, opacity: 1 }}
        transition={{ type: "spring", stiffness: 420, damping: 22 }}
      />
    </span>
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
  days: UsagePeriod | "custom";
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
  manyAccounts,
  locale,
}: {
  provider: string;
  /** The added provider's own name; absent uses the token report's name for `provider`. */
  name?: string;
  tokens: TokenUsageState;
  /** The CLI has added accounts, and its local logs do not split the use between them. */
  manyAccounts: boolean;
  locale: string;
}) {
  const { report } = tokens;
  const malformed = (report?.sources ?? [])
    .filter((item) => item.provider === provider)
    .reduce((sum, item) => sum + item.malformed_records, 0);
  // An empty box would still add the column gap.
  if (!report && !tokens.loading && !tokens.failed) return null;
  return (
    <div className="flex flex-col gap-4" data-usage-tokens={provider}>
      {/* The range filter waits for the first report, so it does not show over an empty part. */}
      {report && (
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
      )}
      {manyAccounts && report && (
        <p className="text-xs text-muted-foreground">{msg("localUsage.tokens.allAccounts")}</p>
      )}
      {tokens.failed && <InlineErrorRow message={msg("localUsage.tokens.loadFailed")} />}
      {report?.pricing.status === "unavailable" && (
        <p className="text-xs text-muted-foreground">{msg("localUsage.pricesOffline")}</p>
      )}
      {!report && tokens.loading && <TokenUsageSkeleton label={msg("localUsage.tokens.loading")} />}
      {malformed > 0 && (
        <p className="text-xs text-muted-foreground">
          {msg("localUsage.malformed", { count: malformed })}
        </p>
      )}
      {report && (
        <TokenUsageBlocks
          usage={providerUsage(report, provider)}
          report={report}
          color={providerColor(provider)}
          name={name ?? providerName(provider)}
          locale={locale}
          loading={tokens.loading}
        />
      )}
    </div>
  );
}

/**
 * The panel body for a loaded or failed report: one switcher picks the CLI, and the screen shows its
 * limits and, under them, its cost and tokens. Split out so tests render it without fetching.
 */
export function LocalCliUsageView({
  report,
  loading,
  failed,
  tokens,
  defaultCli = "claude",
  onCodexReset,
  onSignOut,
  connect = false,
  autoConnect = false,
  onAllowUsage,
  onProviderSignedIn,
}: {
  report: CliUsageReport | null;
  loading: boolean;
  failed: boolean;
  /** The local cost and token report; absent shows only the limits. */
  tokens?: TokenUsageState;
  defaultCli?: CliProvider;
  /** Uses one free Codex limit reset; absent hides the button. */
  onCodexReset?: () => Promise<CliResetOutcome>;
  /** Signs a CLI out on this computer; absent hides the button. */
  onSignOut?: (cli: CliProvider) => Promise<CliLogoutStatus>;
  /** Connect a signed-out CLI in the app; false shows the terminal command instead. */
  connect?: boolean;
  /** Start the sign-in of a signed-out CLI as soon as its tab shows. */
  autoConnect?: boolean;
  /** Allow the read of an added provider's stored key, then read the usage again; absent hides the button. */
  onAllowUsage?: (id: string) => Promise<boolean>;
  /** Read the usage again after an added provider signs in. */
  onProviderSignedIn?: () => void;
}) {
  const locale = getActiveIntlLocale();
  const reduce = useReducedMotion();
  const [selected, setSelected] = useState<string>(defaultCli);
  const setups = useSyncExternalStore(subscribeSetups, readSetups, readSetups);
  // A setup that starts anywhere (the first-start question, the tour, this card) brings its tab to the front.
  const running = CLI_ORDER.find((each) => RUNNING_STEPS.has(setups[each].step)) ?? null;
  const [shownRunning, setShownRunning] = useState(running);
  if (shownRunning !== running) {
    setShownRunning(running);
    if (connect && running) setSelected(running);
  }
  // Every provider the user added gets a tab: its plan use where a reader exists, and its cost and tokens.
  const providers = report?.providers ?? [];
  const covered = new Set(providers.flatMap((item) => (item.usage_key ? [item.usage_key] : [])));
  // A CLI that Skynet reads only from its local logs, and that no added provider covers, shows only cost and tokens.
  const extra = tokens?.report
    ? [...new Set(tokens.report.buckets.map((bucket) => bucket.provider))]
        .filter((provider) => !isCli(provider) && !covered.has(provider))
        .sort(byLogOnlyOrder)
    : [];
  // A tab that the new read or period no longer has falls back, so the screen is never empty.
  const providerEntry = providers.find((item) => item.id === selected) ?? null;
  const shown = isCli(selected) || extra.includes(selected) || providerEntry ? selected : defaultCli;
  const cli = isCli(shown) ? shown : null;
  const added = cli ? null : providerEntry;
  const entryOf = (each: CliProvider) => report?.clis.find((item) => item.cli === each);
  const entry = cli ? entryOf(cli) : undefined;
  const addedAccounts = entry?.accounts ?? [];
  const terminal = cli !== null && connect && report !== null && showsConnect(setups[cli], entry);
  const access = useCliAccess(
    cli,
    // A read from the user's own CLI has no Skynet sign-in to end.
    entry?.quota.status === "ok" && !entry.quota.host,
    // An answer Skynet cannot read does not say whether the CLI is signed in.
    entry !== undefined && !["unavailable", "unknown", "loading"].includes(entry.quota.status),
    connect,
    onSignOut,
  );
  // The added provider whose sign-in terminal is open.
  const [signInFor, setSignInFor] = useState<string | null>(null);
  const switcherRow = useRef<HTMLDivElement>(null);
  const shownName = cli ? cliLabel(cli) : (added?.name ?? providerName(shown));
  const update = useCliUpdate(shown, shownName, switcherRow);
  // With no usage to switch between, the card is only the terminal: its menu picks the CLI.
  const bare =
    terminal &&
    !access.pending &&
    extra.length === 0 &&
    providers.length === 0 &&
    !report.clis.some((each) => each.accounts?.length) &&
    CLI_ORDER.every((each) => showsConnect(setups[each], entryOf(each)));
  return (
    <div className="flex flex-col gap-4">
      {!bare && (
        <div ref={switcherRow} className="flex flex-col gap-2">
          <Segmented
            value={shown}
            onChange={(value) => {
              setSelected(value);
              setSignInFor(null);
            }}
            options={[
              ...CLI_ORDER.map((value) => {
                const state = connect ? cliState(setups[value], entryOf(value)) : null;
                const status =
                  state === "ok"
                    ? msg("localUsage.setup.status.signed_in")
                    : state && msg(setupStatusKey(setups[value]));
                return {
                  value: value as string,
                  label: status ? `${cliLabel(value)}: ${status}` : cliLabel(value),
                  icon: <CliLogo cli={value} />,
                  trailing: <StateMark state={state} />,
                  tip: status ? `${cliLabel(value)} · ${status}` : cliLabel(value),
                };
              }),
              ...providers.map((item) => ({
                value: item.id,
                label: item.name,
                icon: <ProviderLogo slug={item.id} size={16} />,
                tip: item.name,
              })),
              ...extra.map((provider) => ({
                value: provider,
                label: providerName(provider),
                icon: (
                  <span
                    aria-hidden="true"
                    className="size-3 rounded-full"
                    style={{ background: providerColor(provider) }}
                  />
                ),
                tip: providerName(provider),
              })),
            ]}
            label={msg("localUsage.cliToggle")}
            iconOnly
            controls={PANEL_ID}
          />
          {/* The height stays when a CLI has no buttons, so the card does not jump between CLIs. */}
          <div className="flex min-h-8 items-center gap-1">
            <span className="min-w-0 truncate text-sm font-medium" dir="auto">
              {shownName}
            </span>
            <AccountInfo tab={shown} account={entry?.quota.account ?? null} />
            <div className="ms-auto flex shrink-0 items-center gap-1 empty:hidden">
              {update.button}
              {!terminal && access.button}
              {cli && terminal && (
                <AccessButton
                  icon={SignIn}
                  label={msg("local_providers.wizard.step.sign_in")}
                  onClick={() => void setUpClis([cli])}
                  disabled={access.pending || RUNNING_STEPS.has(setups[cli].step)}
                />
              )}
              {added && connect && added.quota.status !== "ok" && (
                <AccessButton
                  icon={SignIn}
                  label={msg("local_providers.wizard.step.sign_in")}
                  onClick={() => setSignInFor(added.id)}
                  disabled={signInFor === added.id}
                />
              )}
              {cli && connect && entry?.quota.host && !terminal && (
                <AccessButton
                  icon={SignIn}
                  label={msg("localUsage.signInForRuns")}
                  onClick={() => void setUpClis([cli])}
                  disabled={access.pending}
                />
              )}
            </div>
          </div>
        </div>
      )}
      {/* The switcher controls this box, so it renders for a log-only CLI too. */}
      <div id={PANEL_ID} className="flex flex-col gap-4">
        {!bare && update.note}
        {cli && (
          <motion.div
            layout={reduce ? false : "size"}
            transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
            className="overflow-hidden"
          >
            {failed && <InlineErrorRow message={msg("localUsage.loadFailed")} />}
            {!report && loading && <QuotaSkeleton cli={cli} />}
            {/* With one account, the limits need no name. */}
            {addedAccounts.length > 0 && (
              <div className="pb-3">
                <SettingsHeading>{cliAccountName({ name: entry?.account_name ?? "" })}</SettingsHeading>
              </div>
            )}
            {/* Each body fades in on its own; an exit animation would hold the next body back. */}
            {terminal ? (
              <div
                key={bare ? "terminal" : `terminal-${cli}`}
                className="flex flex-col gap-3 animate-in fade-in duration-150 motion-reduce:animate-none"
              >
                {access.notes}
                <CliTerminal
                  // With the switcher on screen, the user already picked the CLI.
                  clis={bare ? CLI_ORDER : [cli]}
                  locked={access.pending}
                  // Until the usage read answers, the CLI may turn out to be signed in on this Mac.
                  autoConnect={
                    autoConnect && entry?.quota.status !== "loading" && !entry?.quota.refreshing
                  }
                  reading={setups[cli].step === "done" && entry?.quota.status !== "ok"}
                />
              </div>
            ) : (
              entry && (
                <div
                  key={`usage-${entry.cli}`}
                  className="animate-in fade-in duration-150 motion-reduce:animate-none"
                >
                  <CliQuota
                    entry={entry}
                    locale={locale}
                    onCodexReset={onCodexReset}
                    access={access.notes}
                  />
                </div>
              )
            )}
          </motion.div>
        )}
        {entry &&
          addedAccounts.map((account) => (
            <AddedAccountQuota key={account.id} entry={entry} account={account} locale={locale} />
          ))}
        {added && (
          <div
            key={`provider-${added.id}`}
            className="flex flex-col gap-4 animate-in fade-in duration-150 motion-reduce:animate-none"
          >
            {signInFor === added.id && (
              <ProviderSignIn id={added.id} onReady={() => onProviderSignedIn?.()} />
            )}
            <ProviderQuotaView entry={added} locale={locale} onAllow={onAllowUsage} />
          </div>
        )}
        {tokens && !bare && (
          <TokenParts
            provider={added ? (added.usage_key ?? added.id) : shown}
            name={added?.name}
            tokens={tokens}
            manyAccounts={addedAccounts.length > 0}
            locale={locale}
          />
        )}
      </div>
    </div>
  );
}

/** The number of updates that ended with a new version and still show it. */
const countUpdated = () =>
  Object.values(readUpdates().progress).filter((each) => each.status === "updated").length;

/** How much of the local CLI subscriptions the user used. Renders nothing outside local mode. */
export function LocalCliUsagePanel() {
  const { report: read, loading, fresh, failed, reload, patch } = useLocalCliUsage();
  const tokenUsage = useCliTokenUsage();
  const [signIn, setSignIn] = useState<CliSignIn | null>(null);
  const signingOut = useSyncExternalStore(subscribeLogouts, readLogouts, readLogouts);
  // A read during a logout still sees the CLI signed in, so each running sign-out shows over every read.
  const report = useMemo(() => [...signingOut].reduce(markSignedOut, read), [read, signingOut]);
  // When a logout ends, show the shared last report before paint: it has the logout's result, and this
  // panel's own read can be from before the logout ended. Then read again.
  const shownLogouts = useRef(signingOut);
  useLayoutEffect(() => {
    const ended = [...shownLogouts.current].some((cli) => !signingOut.has(cli));
    shownLogouts.current = signingOut;
    if (!ended) return;
    patch((current) => current);
    reload();
  }, [signingOut, patch, reload]);
  // The cleanup clears both timers, so a new sign-in or an unmount leaves no old timer behind.
  useEffect(() => {
    if (signIn === null || !signInPollActive(report, signIn, Date.now())) return;
    const poll = window.setInterval(reload, SIGN_IN_POLL_MS);
    const stop = window.setTimeout(() => setSignIn(null), signIn.endsAt - Date.now());
    return () => {
      window.clearInterval(poll);
      window.clearTimeout(stop);
    };
  }, [report, signIn, reload]);
  // A CLI that the setup signed in has usage to show: read it at once, then fast until the read shows it.
  // The backend drops its usage cache on each sign-in, but the first read can still miss the new account.
  const setups = useSyncExternalStore(subscribeSetups, readSetups, readSetups);
  const ready = SETUP_CLIS.filter((cli) => setups[cli].step === "done");
  const readyKey = ready.join(",");
  const lastReady = useRef(readyKey);
  useEffect(() => {
    // The hook reads usage on mount; only a CLI that becomes ready later needs a new read.
    const before = lastReady.current.split(",");
    lastReady.current = readyKey;
    const fresh = ready.find((cli) => !before.includes(cli));
    if (!fresh) return;
    reload();
    setSignIn(signInFrom(fresh, { seconds_left: READY_POLL_SECONDS }, Date.now()));
  }, [readyKey, reload]);
  // The usage rows sign in and out too: when an account state changes, read the setup rows again.
  // The setup reads the folders when it mounts, so the first report needs no read of its own.
  const accounts = report?.clis.map((entry) => `${entry.cli}:${entry.quota.status === "reconnect"}`).join(",");
  const lastAccounts = useRef(accounts);
  useEffect(() => {
    const before = lastAccounts.current;
    lastAccounts.current = accounts;
    if (before !== undefined && accounts !== undefined && accounts !== before) void loadLoginFolders(true);
  }, [accounts]);
  useEffect(() => {
    if (isLocalMode()) void refreshUpdates();
  }, []);
  // A new CLI version can read or report its limits in another way, so an ended update reads them again.
  const updated = useSyncExternalStore(subscribeUpdates, countUpdated, countUpdated);
  const lastUpdated = useRef(updated);
  useEffect(() => {
    if (updated > lastUpdated.current) reload();
    lastUpdated.current = updated;
  }, [updated, reload]);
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
  const onSignOut = async (cli: CliProvider) => {
    // Show the sign-out on the click: the CLI's logout command can take seconds. When the logout
    // fails, the overlay goes and the panel shows the last read, which has the CLI signed in.
    // After a sign-out the user picks what to connect, so no other CLI may start on its own.
    SETUP_CLIS.forEach(holdAutoConnect);
    setFailedLogout(cli, false);
    setRunningLogout(cli, true);
    setSignIn((current) => afterSignOut(current, cli));
    const status = await postCliLogout(cli).catch((): CliLogoutStatus => "error");
    // The last read can be from before the logout ended, so keep the sign-out until the fresh read.
    if (status === "signed_out") patch((current) => markSignedOut(current, cli));
    // Set the note while the logout still runs, so the overlay's signed-out state does not clear it.
    setFailedLogout(cli, status !== "signed_out");
    setRunningLogout(cli, false);
    // Also after a failure, because a failed logout can still have signed the CLI out.
    tellAccountsChanged(cli, status === "signed_out" ? false : undefined);
    return status;
  };
  return (
    <div className="flex flex-col gap-4" data-setup="cli-subscriptions">
      <LocalCliUsageView autoConnect={fresh}
        report={report}
        tokens={{
          report: tokenUsage.report,
          loading: tokenUsage.loading,
          failed: tokenUsage.failed,
          days: tokenUsage.days,
          customFrom: tokenUsage.customFrom,
          customTo: tokenUsage.customTo,
          onDays: tokenUsage.setDays,
          onCustom: tokenUsage.setCustom,
        }}
        loading={loading}
        failed={failed}
        onCodexReset={onCodexReset}
        onSignOut={onSignOut}
        onAllowUsage={onAllowUsage}
        onProviderSignedIn={reload}
        connect
      />
    </div>
  );
}
