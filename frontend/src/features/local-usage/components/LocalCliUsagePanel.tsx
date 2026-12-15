"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ComponentType, type ReactNode } from "react";

import type { CliProvider } from "@/features/billing";
import { cliLabel } from "@/features/local-runtime";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { CliLogo } from "@/shared/ui/cli-logo";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ArrowCounterClockwise, Check, Coins, Crown, Envelope, Gift, Info, Key, SignOut, Warning } from "@/shared/ui/icons";
import { InfoRows } from "@/shared/ui/info-rows";
import { ComposerLoader } from "@/shared/ui/agent/composer-loader";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { ProgressBar } from "@/shared/ui/progress-bar";
import { Segmented } from "@/shared/ui/segmented";
import {
  SETUP_CLIS,
  loadLoginFolders,
  postCliLogin,
  postCliLogout,
  postCliReset,
  readSetups,
  subscribeSetups,
  useLocalCliUsage,
} from "../hooks/use-local-cli-usage";
import {
  CLI_USAGE_WINDOWS,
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
  type CliAccount,
  type CliCredits,
  type CliLoginResult,
  type CliLogoutStatus,
  type CliModelLimit,
  type CliSignIn,
  type CliQuotaWindow,
  type CliUsageEntry,
  type CliUsageReport,
  type CliUsageWindow,
  type CliResetOutcome,
} from "../lib/cli-usage";
import {
  readEndedLogouts,
  readFailedLogouts,
  readLogouts,
  setEndedLogout,
  setFailedLogout,
  setRunningLogout,
  subscribeLogouts,
} from "../lib/logout-store";
import { SubscriptionsSetup } from "./SubscriptionsSetup";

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

const PANEL_ID = "local-cli-usage-panel";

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

/** An info icon whose tooltip names the account and plan the CLI is signed in as, or says the CLI does not report them. */
function AccountInfo({ cli, account }: { cli: CliProvider; account: CliAccount | null }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          aria-label={msg("localUsage.accountInfo")}
          className="inline-flex size-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/45"
        >
          <Info className="size-4" aria-hidden="true" />
        </button>
      </TooltipTrigger>
      <TooltipContent
        side="top"
        dir={getActiveDir()}
        className="max-w-(--radix-tooltip-content-available-width) text-start"
      >
        {account ? (
          <InfoRows
            rows={[
              { icon: Envelope, label: msg("localUsage.account"), value: account.email, dir: "ltr" },
              ...(account.plan ? [{ icon: Crown, label: msg("localUsage.plan"), value: account.plan, dir: "auto" as const }] : []),
            ]}
          />
        ) : (
          msg("localUsage.accountUnknown", { cli: cliLabel(cli) })
        )}
      </TooltipContent>
    </Tooltip>
  );
}

function QuotaRow({ label, quota, locale }: { label: string; quota: CliModelLimit | CliQuotaWindow; locale: string }) {
  const resets = quota.resets_at ? formatReset(quota.resets_at, locale) : null;
  const tone = quota.used_percent >= 100 ? "danger" : quota.used_percent >= 80 ? "warning" : "primary";
  return (
    <div className="grid grid-cols-[minmax(0,10rem)_1fr_auto] items-center gap-x-4 gap-y-1">
      <div className="min-w-0">
        <p className="truncate text-sm font-medium">{label}</p>
        {resets && <p className="text-xs text-muted-foreground">{msg("localUsage.resets", { time: resets })}</p>}
      </div>
      <ProgressBar value={quota.used_percent} tone={tone} aria-label={label} />
      <span className="text-sm tabular-nums text-muted-foreground">
        {msg("localUsage.used", { percent: formatPercent(quota.used_percent, locale) })}
      </span>
    </div>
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
 * Sign-in and sign-out for the shown CLI: an icon button for the CLI toggle row, and the notes for the card.
 *
 * Args:
 *   cli: The CLI tab on show.
 *   signedIn: Whether that CLI reports a signed-in account.
 *   enabled: False when the CLI status is unknown, which shows neither part.
 *   onSignIn: Starts the CLI's own sign-in; absent shows the terminal command instead.
 *   onSignOut: Signs the CLI out; absent hides the sign-out button.
 *
 * Returns:
 *   The button and the notes, each null when there is nothing to show.
 */
function useCliAccess(
  cli: CliProvider,
  signedIn: boolean,
  enabled: boolean,
  onSignIn?: (cli: CliProvider) => Promise<CliLoginResult>,
  onSignOut?: (cli: CliProvider) => Promise<CliLogoutStatus>,
): { button: ReactNode; notes: ReactNode } {
  const name = cliLabel(cli);
  // A request keeps its own CLI busy until it ends, also while the user looks at another tab.
  const [busy, setBusy] = useState<ReadonlySet<CliProvider>>(() => new Set());
  // A logout outlives this component, so a panel that opens again during it reads the shared store.
  const loggingOut = useSyncExternalStore(subscribeLogouts, readLogouts, readLogouts).has(cli);
  const pending = busy.has(cli) || loggingOut;
  const [result, setResult] = useState<CliLoginResult | null>(null);
  const [ownSignOutFailed, setSignOutFailed] = useState(false);
  // The failure note also outlives this component, so a panel that opens again after the logout shows it.
  const sharedSignOutFailed = useSyncExternalStore(
    subscribeLogouts,
    readFailedLogouts,
    readFailedLogouts,
  ).has(cli);
  const signOutFailed = ownSignOutFailed || sharedSignOutFailed;
  const signedOutHere = useSyncExternalStore(subscribeLogouts, readEndedLogouts, readEndedLogouts).has(cli);
  // A request that ends after the user moves to another tab or account state must not write its own result
  // there, also when the user comes back to the same tab before it ends. So each reset counts, not the account
  // text. The panel's shared sign-out note has its own rule, below.
  const [shown, setShown] = useState(0);
  // Notes about another CLI tab or an old account state must not carry over, not even for one frame.
  const account = `${cli}:${signedIn}`;
  const [shownAccount, setShownAccount] = useState(account);
  // A sign-out shows on the click and comes back if the logout fails. That change is the request's own,
  // so it keeps the request's result. Another tab is never the request's own.
  const ownChange = pending && shownAccount.startsWith(`${cli}:`);
  if (shownAccount !== account && !ownChange) {
    setShownAccount(account);
    setShown((n) => n + 1);
    setResult(null);
    setSignOutFailed(false);
  }
  // A CLI that is signed out for real needs no note about an old failed sign-out.
  useEffect(() => {
    if (!signedIn && !loggingOut) setFailedLogout(cli, false);
  }, [cli, signedIn, loggingOut]);
  // A new sign-in replaces the revoked-token advice; only a change to signed in clears it.
  const wasSignedIn = useRef(`${cli}:${signedIn}`);
  useEffect(() => {
    if (signedIn && wasSignedIn.current === `${cli}:false`) setEndedLogout(cli, false);
    wasSignedIn.current = `${cli}:${signedIn}`;
  }, [cli, signedIn]);
  // The shared note shows also when the logout fails after the user comes back to the tab, because the
  // failure puts the CLI back to signed in. It goes when the user leaves the tab, so it does not stay forever.
  const lastCli = useRef(cli);
  useEffect(() => {
    if (lastCli.current !== cli) setFailedLogout(lastCli.current, false);
    lastCli.current = cli;
  }, [cli]);
  const liveShown = useRef(shown);
  useEffect(() => {
    liveShown.current = shown;
  }, [shown]);
  // The backend stops a sign-in that nobody finishes, so the waiting note goes with it.
  useEffect(() => {
    if (result?.status !== "started") return;
    const timer = window.setTimeout(() => setResult(null), result.seconds_left * 1_000);
    return () => window.clearTimeout(timer);
  }, [result]);
  if (!enabled) return { button: null, notes: null };
  if (!signedIn && !onSignIn) {
    return {
      button: null,
      notes: (
        <p className="flex items-start gap-1.5 text-sm text-[var(--warning)]">
          <Warning className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          {msg("localUsage.reconnect", { cli: name, command: LOGIN_COMMAND[cli] })}
        </p>
      ),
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
  const signIn = async () => {
    if (!onSignIn) return;
    const started = shown;
    const next = await track(() =>
      onSignIn(cli).catch(
        (): CliLoginResult => ({ status: "error", url: null, seconds_left: null }),
      ),
    );
    if (liveShown.current !== started) return;
    setResult(next);
  };
  const signOut = async () => {
    if (!onSignOut) return;
    const started = shown;
    setSignOutFailed(false);
    const status = await track(() => onSignOut(cli).catch((): CliLogoutStatus => "error"));
    // Set before the check below: the revoke note must show also when the account state changed meanwhile.
    setEndedLogout(cli, status === "signed_out");
    if (liveShown.current !== started) return;
    setSignOutFailed(status !== "signed_out");
  };
  const button = signedIn ? (
    onSignOut && (
      <AccessButton
        icon={SignOut}
        label={msg("localUsage.signOut")}
        onClick={() => void signOut()}
        disabled={pending}
      />
    )
  ) : (
    <AccessButton
      icon={Key}
      label={msg("localUsage.signIn")}
      onClick={() => void signIn()}
      disabled={pending}
    />
  );
  const notes = (
    <>
      {!signedIn && (
        <p className="flex items-start gap-1.5 text-sm text-[var(--warning)]">
          <Warning className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          {msg("localUsage.signedOut", { cli: name })}
        </p>
      )}
      {/* Sign-out deletes only the local copy of the one-year setup-token; Anthropic keeps it valid (SKY-1246). */}
      {!signedIn && signedOutHere && cli === "claude" && (
        <p className="text-sm text-muted-foreground">{msg("localUsage.revokeClaudeToken")}</p>
      )}
      <p aria-live="polite" className="text-xs text-muted-foreground empty:hidden">
        {result?.status === "started" && (
          <>
            {msg("localUsage.signInWaiting")}
            {result.url && (
              <>
                {" "}
                <a href={result.url} target="_blank" rel="noreferrer" className="text-foreground underline underline-offset-2">
                  {msg("localUsage.signInLink")}
                </a>
              </>
            )}
          </>
        )}
        {result?.status === "error" && msg("localUsage.signInFailed", { command: LOGIN_COMMAND[cli] })}
        {signedIn &&
          signOutFailed &&
          (LOGOUT_COMMAND[cli]
            ? msg("localUsage.signOutFailed", { command: LOGOUT_COMMAND[cli] })
            : msg("localUsage.signOutFailedTui", { cli: name, command: LOGIN_COMMAND[cli] }))}
      </p>
    </>
  );
  return { button, notes };
}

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
  const windows = CLI_USAGE_WINDOWS.flatMap((window) => quota.windows.filter((item) => item.window === window));
  const models = quota.models ?? [];
  const credits = entry.cli === "codex" ? (quota.credits ?? null) : null;
  return (
    <div className="flex flex-col gap-4">
      {access}
      {quota.status === "unavailable" && <InlineErrorRow message={msg("localUsage.unavailable", { cli: name })} />}
      {quota.status === "unknown" && (
        <p className="text-sm text-muted-foreground">{msg("localUsage.unknown", { cli: name })}</p>
      )}
      {quota.status === "ok" && windows.length === 0 && (
        <p className="text-sm text-muted-foreground">{msg("localUsage.noWindows", { cli: name })}</p>
      )}
      {quota.status === "ok" &&
        windows.map((item) => (
          <QuotaRow key={item.window} label={msg(WINDOW_KEYS[item.window])} quota={item} locale={locale} />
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
/** The panel body for a loaded or failed report; split out so tests render it without fetching. */
export function LocalCliUsageView({
  report,
  loading,
  failed,
  defaultCli = "claude",
  onCodexReset,
  onSignIn,
  onSignOut,
}: {
  report: CliUsageReport | null;
  loading: boolean;
  failed: boolean;
  defaultCli?: CliProvider;
  /** Uses one free Codex limit reset; absent hides the button. */
  onCodexReset?: () => Promise<CliResetOutcome>;
  /** Starts a CLI's own sign-in; absent shows the terminal command instead. */
  onSignIn?: (cli: CliProvider) => Promise<CliLoginResult>;
  /** Signs a CLI out on this computer; absent hides the button. */
  onSignOut?: (cli: CliProvider) => Promise<CliLogoutStatus>;
}) {
  const locale = getActiveIntlLocale();
  const [cli, setCli] = useState<CliProvider>(defaultCli);
  const entry = report?.clis.find((item) => item.cli === cli);
  const access = useCliAccess(
    cli,
    entry?.quota.status === "ok",
    // An answer Skynet cannot read does not say whether the CLI is signed in.
    entry !== undefined && entry.quota.status !== "unavailable" && entry.quota.status !== "unknown",
    onSignIn,
    onSignOut,
  );
  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-1">
        <Segmented
          value={cli}
          onChange={setCli}
          options={CLI_ORDER.map((value) => ({
            value,
            label: cliLabel(value),
            icon: <CliLogo cli={value} />,
            tip: cliLabel(value),
          }))}
          label={msg("localUsage.cliToggle")}
          size="sm"
          iconOnly
          controls={PANEL_ID}
        />
        {entry?.quota.status === "ok" && (
          <AccountInfo cli={entry.cli} account={entry.quota.account ?? null} />
        )}
        {access.button && <div className="ms-auto">{access.button}</div>}
      </div>
      <ComposerLoader active={!report && loading} radius={8}>
        <div id={PANEL_ID} className="rounded-lg border border-border p-4">
          {failed && <InlineErrorRow message={msg("localUsage.loadFailed")} />}
          {!report && loading && (
            <p className="agent-shimmer-text text-sm text-muted-foreground">{msg("localUsage.loading")}</p>
          )}
          {entry && (
            <CliQuota
              key={entry.cli}
              entry={entry}
              locale={locale}
              onCodexReset={onCodexReset}
              access={access.notes}
            />
          )}
        </div>
      </ComposerLoader>
    </div>
  );
}

/** How much of the local CLI subscriptions the user used. Renders nothing outside local mode. */
export function LocalCliUsagePanel() {
  const { report: read, loading, failed, reload, patch } = useLocalCliUsage();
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
  // A CLI that the setup signed in has usage to show: read it at once.
  const setups = useSyncExternalStore(subscribeSetups, readSetups, readSetups);
  const ready = SETUP_CLIS.filter((cli) => setups[cli].step === "done").join(",");
  const lastReady = useRef(ready);
  useEffect(() => {
    // The hook reads usage on mount; only a CLI that becomes ready later needs a new read.
    const before = lastReady.current;
    lastReady.current = ready;
    if (ready && ready !== before) reload();
  }, [ready, reload]);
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
  const onSignIn = async (cli: CliProvider) => {
    const result = await postCliLogin(cli);
    if (result.status === "started") {
      setSignIn(signInFrom(cli, result, Date.now()));
    }
    return result;
  };
  const onSignOut = async (cli: CliProvider) => {
    // Show the sign-out on the click: the CLI's logout command can take seconds. When the logout
    // fails, the overlay goes and the panel shows the last read, which has the CLI signed in.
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
      <SubscriptionsSetup variant="settings" />
      <LocalCliUsageView
        report={report}
        loading={loading}
        failed={failed}
        onCodexReset={onCodexReset}
        onSignIn={onSignIn}
        onSignOut={onSignOut}
      />
    </div>
  );
}
