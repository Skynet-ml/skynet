"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ComponentType, type ReactNode } from "react";
import { motion, useReducedMotion } from "motion/react";

import type { CliProvider } from "@/features/billing";
import { cliLabel } from "@/features/local-runtime";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { CliLogo } from "@/shared/ui/cli-logo";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import {
  ArrowClockwise,
  ArrowCounterClockwise,
  Check,
  Coins,
  Gift,
  SignIn,
  SignOut,
  Warning,
} from "@/shared/ui/icons";
import { ComposerLoader } from "@/shared/ui/agent/composer-loader";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { Segmented } from "@/shared/ui/segmented";
import { Spinner } from "@/shared/ui/spinner";
import {
  holdAutoConnect,
  RUNNING_STEPS,
  SETUP_CLIS,
  loadLoginFolders,
  postCliLogout,
  postCliReset,
  readSetups,
  subscribeSetups,
  useLocalCliUsage,
  type CliSetup,
  setUpClis,
} from "../hooks/use-local-cli-usage";
import {
  CLI_USAGE_WINDOWS,
  RESET_RESULT_KEYS,
  formatCount,
  formatCredits,
  afterSignOut,
  markSignedOut,
  signInFrom,
  signInPollActive,
  SIGN_IN_POLL_MS,
  type CliCredits,
  type CliLogoutStatus,
  type CliSignIn,
  type CliUsageEntry,
  type CliUsageReport,
  type CliUsageWindow,
  type CliResetOutcome,
} from "../lib/cli-usage";
import {
  readFailedLogouts,
  readLogouts,
  setFailedLogout,
  setRunningLogout,
  subscribeLogouts,
} from "../lib/logout-store";
import { USAGE_PERIODS, useCliTokenUsage, type UsagePeriod } from "../hooks/use-cli-token-usage";
import { providerUsage, type TokenReport } from "../lib/token-usage";
import { ink, PROVIDER_COLORS, WINDOW_MINUTES, type UsageProvider } from "../lib/usage-chart";
import { AccountInfo } from "./AccountInfo";
import { CliTerminal, setupStatusKey } from "./CliTerminal";
import { LimitCard, TokenUsageBlocks } from "./TokenUsage";

const CLI_ORDER: readonly CliProvider[] = ["claude", "codex", "antigravity"];

const WINDOW_KEYS: Record<CliUsageWindow, MessageKey> = {
  "5h": "localUsage.window.5h",
  "7d": "localUsage.window.7d",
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
          variant="outline"
          aria-label={label}
          onClick={onClick}
          disabled={disabled}
        >
          <Icon className="size-4" aria-hidden="true" />
        </Button>
      </TooltipTrigger>
      <TooltipContent side="top" dir={getActiveDir()}>
        {label}
      </TooltipContent>
    </Tooltip>
  );
}

/** One titled block of the card, under a rule, so every CLI shows the same sections. */
function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-3 border-t border-border/60 pt-4">
      <p className="text-base font-medium text-foreground">{title}</p>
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
              variant="outline"
              aria-label={msg("localUsage.reset.use")}
              onClick={() => {
                setOutcome(null);
                setConfirming(true);
              }}
            >
              <ArrowCounterClockwise className="rtl:-scale-x-100" aria-hidden="true" />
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
 *   cli: The CLI of the section.
 *   signedIn: Whether that CLI reports a signed-in account.
 *   enabled: False when the CLI status is unknown, which shows neither part.
 *   connect: The card connects a signed-out CLI in the app; false shows the terminal command instead.
 *   onSignOut: Signs the CLI out; absent hides the sign-out button.
 *
 * Returns:
 *   The button and the notes, each null when there is nothing to show.
 */
function useCliAccess(
  cli: CliProvider,
  signedIn: boolean,
  enabled: boolean,
  connect: boolean,
  onSignOut?: (cli: CliProvider) => Promise<CliLogoutStatus>,
): { button: ReactNode; notes: ReactNode; pending: boolean } {
  const name = cliLabel(cli);
  // A request keeps its own CLI busy until it ends.
  const [busy, setBusy] = useState<ReadonlySet<CliProvider>>(() => new Set());
  // A logout outlives this component, so a panel that opens again during it reads the shared store.
  const loggingOut = useSyncExternalStore(subscribeLogouts, readLogouts, readLogouts).has(cli);
  const pending = busy.has(cli) || loggingOut;
  const [ownSignOutFailed, setSignOutFailed] = useState(false);
  // The failure note also outlives this component, so a panel that opens again after the logout shows it.
  const sharedSignOutFailed = useSyncExternalStore(
    subscribeLogouts,
    readFailedLogouts,
    readFailedLogouts,
  ).has(cli);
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
    if (!signedIn && !loggingOut) setFailedLogout(cli, false);
  }, [cli, signedIn, loggingOut]);
  const liveShown = useRef(shown);
  useEffect(() => {
    liveShown.current = shown;
  }, [shown]);
  if (!enabled) return { button: null, notes: null, pending };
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

/** The limits of one CLI, as T3 Code's limit cards: what is left, the pace and the reset. */
function CliQuota({
  entry,
  locale,
  now,
  onCodexReset,
  access,
}: {
  entry: CliUsageEntry;
  locale: string;
  now: number;
  onCodexReset?: () => Promise<CliResetOutcome>;
  access: ReactNode;
}) {
  const name = cliLabel(entry.cli);
  const color = PROVIDER_COLORS[entry.cli];
  const { quota } = entry;
  const windows = CLI_USAGE_WINDOWS.flatMap((window) => quota.windows.filter((item) => item.window === window));
  const models = quota.models ?? [];
  const credits = entry.cli === "codex" ? (quota.credits ?? null) : null;
  return (
    <div className="flex flex-col gap-3">
      <h4 className="text-base font-medium">{msg("localUsage.limits")}</h4>
      {access}
      {quota.status === "loading" && (
        <p className="agent-shimmer-text text-sm text-muted-foreground">{msg("localUsage.loading")}</p>
      )}
      {quota.status === "unavailable" && <InlineErrorRow message={msg("localUsage.unavailable", { cli: name })} />}
      {quota.status === "unknown" && (
        <p className="text-sm text-muted-foreground">{msg("localUsage.unknown", { cli: name })}</p>
      )}
      {quota.status === "ok" && windows.length === 0 && (
        <p className="text-sm text-muted-foreground">{msg("localUsage.noWindows", { cli: name })}</p>
      )}
      <div className="grid gap-3 @2xl:grid-cols-2">
        {quota.status === "ok" &&
          windows.map((item) => (
            <LimitCard
              key={item.window}
              label={msg(WINDOW_KEYS[item.window])}
              usedPercent={item.used_percent}
              resetsAt={item.resets_at}
              windowMinutes={WINDOW_MINUTES[item.window]}
              color={color}
              locale={locale}
              now={now}
            />
          ))}
        {/* A model limit does not say how long its window is, so it shows no pace. */}
        {models.map((model) => (
          <LimitCard
            key={model.name}
            label={model.name}
            usedPercent={model.used_percent}
            resetsAt={model.resets_at}
            windowMinutes={null}
            color={color}
            locale={locale}
            now={now}
          />
        ))}
      </div>
      {credits && (
        <Section title={msg("localUsage.extras")}>
          <CodexCredits credits={credits} locale={locale} onReset={onCodexReset} />
        </Section>
      )}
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

/** The display name of a CLI that the token report names. */
function providerName(provider: string): string {
  return (CLI_ORDER as readonly string[]).includes(provider)
    ? cliLabel(provider as CliProvider)
    : (TOKEN_ONLY_NAMES[provider] ?? provider);
}

/** The color of a CLI on its bars and charts; a CLI that T3 Code does not know gets the ink color. */
function providerColor(provider: string): string {
  return provider in PROVIDER_COLORS ? PROVIDER_COLORS[provider as UsageProvider] : ink(100);
}

/** The local token report and its period, for the page header and each CLI's cost and token parts. */
export interface TokenUsageState {
  report: TokenReport | null;
  loading: boolean;
  failed: boolean;
  days: UsagePeriod;
  onDays: (days: UsagePeriod) => void;
  onRefresh: () => void;
}

/** The time now, read again each minute, so the limit cards count down. */
function useMinuteClock(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}

/** The page title, the period toggle and the refresh button. */
function PageHeader({ tokens }: { tokens: TokenUsageState }) {
  const label = msg("localUsage.page.refresh");
  return (
    <div className="flex flex-wrap items-center gap-2">
      <h2 className="me-auto text-lg font-semibold">{msg("localUsage.page.title")}</h2>
      <Segmented
        value={String(tokens.days)}
        onChange={(value) => tokens.onDays(Number(value) as UsagePeriod)}
        options={USAGE_PERIODS.map((days) => ({
          value: String(days),
          label: msg(`localUsage.period.${days}`),
        }))}
        label={msg("localUsage.period.label")}
        size="sm"
      />
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            size="icon-sm"
            variant="outline"
            aria-label={label}
            onClick={tokens.onRefresh}
            disabled={tokens.loading}
          >
            <ArrowClockwise
              className={cn("size-4", tokens.loading && "motion-safe:animate-spin")}
              aria-hidden="true"
            />
          </Button>
        </TooltipTrigger>
        <TooltipContent side="top" dir={getActiveDir()}>
          {label}
        </TooltipContent>
      </Tooltip>
    </div>
  );
}

/** The cost and token parts of one CLI, or nothing before the token report loads. */
function TokenParts({
  provider,
  tokens,
  locale,
}: {
  provider: string;
  tokens?: TokenUsageState;
  locale: string;
}) {
  if (!tokens?.report) return null;
  const { report } = tokens;
  const malformed = report.sources
    .filter((item) => item.provider === provider)
    .reduce((sum, item) => sum + item.malformed_records, 0);
  return (
    <>
      {malformed > 0 && (
        <p className="text-xs text-muted-foreground">
          {msg("localUsage.malformed", { count: malformed })}
        </p>
      )}
      <TokenUsageBlocks
        usage={providerUsage(report, provider)}
        report={report}
        color={providerColor(provider)}
        name={providerName(provider)}
        locale={locale}
        loading={tokens.loading}
      />
    </>
  );
}

/** One CLI on the page: its name and account, then its limits or its connect terminal, then cost and tokens. */
function CliSection({
  cli,
  entry,
  setup,
  connect,
  locale,
  now,
  tokens,
  onCodexReset,
  onSignOut,
}: {
  cli: CliProvider;
  entry: CliUsageEntry | undefined;
  setup: CliSetup;
  connect: boolean;
  locale: string;
  now: number;
  tokens?: TokenUsageState;
  onCodexReset?: () => Promise<CliResetOutcome>;
  onSignOut?: (cli: CliProvider) => Promise<CliLogoutStatus>;
}) {
  const terminal = connect && showsConnect(setup, entry);
  const access = useCliAccess(
    cli,
    // A read from the user's own CLI has no Skynet sign-in to end.
    entry?.quota.status === "ok" && !entry.quota.host,
    // An answer Skynet cannot read does not say whether the CLI is signed in.
    entry !== undefined && !["unavailable", "unknown", "loading"].includes(entry.quota.status),
    connect,
    onSignOut,
  );
  const state = connect ? cliState(setup, entry) : null;
  const status =
    state === "ok" ? msg("localUsage.setup.status.signed_in") : state && msg(setupStatusKey(setup));
  return (
    <section
      data-usage-cli={cli}
      aria-labelledby={`local-usage-${cli}`}
      className="flex flex-col gap-6 border-t border-border/60 pt-6"
    >
      <div className="flex flex-wrap items-center gap-2">
        <CliLogo cli={cli} />
        <h3 id={`local-usage-${cli}`} className="text-lg font-semibold">
          {cliLabel(cli)}
        </h3>
        <StateMark state={state} />
        {status && <span className="text-xs text-muted-foreground">{status}</span>}
        {entry && (entry.quota.status === "ok" || entry.quota.account) && !terminal && (
          <AccountInfo cli={entry.cli} account={entry.quota.account ?? null} />
        )}
        {access.button && !terminal && <div className="ms-auto">{access.button}</div>}
        {connect && entry?.quota.host && !terminal && (
          <div className="ms-auto">
            <AccessButton
              icon={SignIn}
              label={msg("localUsage.signInForRuns")}
              onClick={() => void setUpClis([cli])}
              disabled={access.pending}
            />
          </div>
        )}
      </div>
      {terminal ? (
        <div className="flex flex-col gap-3">
          {access.notes}
          <CliTerminal
            clis={[cli]}
            locked={access.pending}
            // A section's terminal starts a sign-in only on the user's pick: the page shows the
            // other CLIs' usage, so the user did not ask to connect this one yet.
            reading={setup.step === "done" && entry?.quota.status !== "ok"}
          />
        </div>
      ) : (
        entry && (
          <CliQuota
            entry={entry}
            locale={locale}
            now={now}
            onCodexReset={onCodexReset}
            access={access.notes}
          />
        )
      )}
      <TokenParts provider={cli} tokens={tokens} locale={locale} />
    </section>
  );
}

/** A CLI that Skynet reads only from its local logs: no sign-in and no limits, only cost and tokens. */
function TokenOnlySection({
  provider,
  tokens,
  locale,
}: {
  provider: string;
  tokens: TokenUsageState;
  locale: string;
}) {
  const name = providerName(provider);
  return (
    <section
      data-usage-cli={provider}
      aria-labelledby={`local-usage-${provider}`}
      className="flex flex-col gap-6 border-t border-border/60 pt-6"
    >
      <div className="flex items-center gap-2">
        {(CLI_ORDER as readonly string[]).includes(provider) ? (
          <CliLogo cli={provider as CliProvider} />
        ) : (
          <span
            aria-hidden="true"
            className="size-3 rounded-full"
            style={{ background: providerColor(provider) }}
          />
        )}
        <h3 id={`local-usage-${provider}`} className="text-lg font-semibold">
          {name}
        </h3>
      </div>
      <TokenParts provider={provider} tokens={tokens} locale={locale} />
    </section>
  );
}

/**
 * The panel body for a loaded or failed report, as one page with a section for each CLI; split out
 * so tests render it without fetching.
 */
export function LocalCliUsageView({
  report,
  loading,
  failed,
  tokens,
  onCodexReset,
  onSignOut,
  connect = false,
  autoConnect = false,
}: {
  report: CliUsageReport | null;
  loading: boolean;
  failed: boolean;
  /** The local cost and token report; absent shows only the limits. */
  tokens?: TokenUsageState;
  /** Uses one free Codex limit reset; absent hides the button. */
  onCodexReset?: () => Promise<CliResetOutcome>;
  /** Signs a CLI out on this computer; absent hides the button. */
  onSignOut?: (cli: CliProvider) => Promise<CliLogoutStatus>;
  /** Connect a signed-out CLI in the app; false shows the terminal command instead. */
  connect?: boolean;
  /** With no CLI connected, start the first sign-in as soon as the page shows. */
  autoConnect?: boolean;
}) {
  const locale = getActiveIntlLocale();
  const now = useMinuteClock();
  const setups = useSyncExternalStore(subscribeSetups, readSetups, readSetups);
  const loggingOut = useSyncExternalStore(subscribeLogouts, readLogouts, readLogouts);
  const entryOf = (cli: CliProvider) => report?.clis.find((item) => item.cli === cli);
  const connects = (cli: CliProvider) =>
    connect && report !== null && showsConnect(setups[cli], entryOf(cli));
  // With no usage to show for any CLI, the page has one terminal whose menu picks the CLI.
  const bare = loggingOut.size === 0 && CLI_ORDER.every(connects);
  const sections = bare
    ? []
    : CLI_ORDER.filter((cli) => entryOf(cli) !== undefined || connects(cli));
  const extra = tokens?.report
    ? [...new Set(tokens.report.buckets.map((bucket) => bucket.provider))].filter(
        (provider) => !(sections as readonly string[]).includes(provider),
      )
    : [];
  return (
    <div className="@container flex flex-col gap-6">
      {tokens && <PageHeader tokens={tokens} />}
      {failed && <InlineErrorRow message={msg("localUsage.loadFailed")} />}
      {tokens?.failed && <InlineErrorRow message={msg("localUsage.tokens.loadFailed")} />}
      {tokens?.report?.pricing.status === "unavailable" && (
        <p className="text-xs text-muted-foreground">{msg("localUsage.pricesOffline")}</p>
      )}
      {tokens && !tokens.report && tokens.loading && (
        <p className="agent-shimmer-text text-sm text-muted-foreground">
          {msg("localUsage.tokens.loading")}
        </p>
      )}
      <ComposerLoader active={!report && loading} radius={8}>
        <div className="flex flex-col gap-8">
          {!report && loading && (
            <p className="agent-shimmer-text text-sm text-muted-foreground">{msg("localUsage.loading")}</p>
          )}
          {bare && (
            <CliTerminal
              clis={CLI_ORDER}
              locked={false}
              autoConnect={
                autoConnect &&
                CLI_ORDER.every(
                  (cli) =>
                    entryOf(cli)?.quota.status !== "loading" && !entryOf(cli)?.quota.refreshing,
                )
              }
              reading={CLI_ORDER.some(
                (cli) => setups[cli].step === "done" && entryOf(cli)?.quota.status !== "ok",
              )}
            />
          )}
          {sections.map((cli) => (
            <CliSection
              key={cli}
              cli={cli}
              entry={entryOf(cli)}
              setup={setups[cli]}
              connect={connect}
              locale={locale}
              now={now}
              tokens={tokens}
              onCodexReset={onCodexReset}
              onSignOut={onSignOut}
            />
          ))}
          {tokens &&
            extra.map((provider) => (
              <TokenOnlySection
                key={provider}
                provider={provider}
                tokens={tokens}
                locale={locale}
              />
            ))}
        </div>
      </ComposerLoader>
    </div>
  );
}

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
  if (!isLocalMode()) return null;
  const onCodexReset = async () => {
    const outcome = await postCliReset("codex");
    reload();
    return outcome;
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
          onDays: tokenUsage.setDays,
          onRefresh: () => {
            reload();
            tokenUsage.refresh();
          },
        }}
        loading={loading}
        failed={failed}
        onCodexReset={onCodexReset}
        onSignOut={onSignOut}
        connect
      />
    </div>
  );
}
