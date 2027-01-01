"use client";

/*
 * The accounts of the coding CLIs on this Mac, in Settings → CLI providers.
 * A CLI that cannot safely keep two accounts shows its one sign-in as Account 1.
 * Each account signs in through the CLI's own login in the shared sign-in
 * terminal; Skynet never sees or copies a credential.
 */

import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import * as React from "react";
import { Reorder, useDragControls } from "motion/react";
import { toast } from "react-toastify";
import { loadLoginFolders, useCliSignOut } from "@/features/local-usage";
import { ManagedNote, useCliPolicy } from "@/features/managed-policy";
import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { rememberLayout, useLayoutHint } from "@/shared/lib/layout-hint";
import { formatMsg, msg } from "@/shared/lib/messages";
import { DotsSixVertical, Palette, Plus, SignIn, SignOut, UserCircle, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SETTINGS_TITLE_CLASS, SettingsHeading } from "@/shared/ui/settings-row";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { ColorDot, StatusPill } from "@/shared/ui/status-badge";
import { Bone, IconBone, IconButtonBone, TextBone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { MovableRow, RowPresence } from "@/shared/ui/list-motion";
import { PairedFields, PairedMay } from "@/shared/ui/paired-may";
import {
  accountLogin,
  addCliAccount,
  cliAccountNumber,
  cliAccountStatus,
  orderCliAccounts,
  providerSignIn,
  signOutCliAccount,
  signOutProvider,
  useCliAccounts,
} from "../hooks/use-cli-accounts";
import { providersLoading, useHostCliProviders } from "../hooks/use-host-cli-providers";
import { useEngineAccounts } from "../hooks/use-engine-accounts";
import { useLiveEngineAccount } from "../hooks/use-live-engine-account";
import type { HostCliProvider } from "../lib/add-provider";
import {
  ACCOUNTS_CHANGED_EVENT,
  ACCOUNT_CLIS,
  FIRST_ACCOUNT,
  accountErrorKey,
  type CliAccount,
  tellAccountsChanged,
} from "../lib/cli-accounts";
import { type EngineAccountInfo, engineAccountId } from "../lib/engine-accounts";
import { ANTIGRAVITY } from "../lib/local-models";
import { AgentModelServers } from "./AgentModelServers";
import { AgentSignInAddress } from "./AgentSignInAddress";
import { announceChange, SignInStep, TERMINAL_CLIS } from "./ProviderSetup";
import { RemoveEngineInstall } from "./RemoveEngineInstall";
import { UnfinishedSignIns } from "./UnfinishedSignIns";

/** The CLIs that the engine can download itself. */
const ENGINE_SIGN_IN = { signed_in: true, signed_out: false, unknown: null } as const;
const ENGINE_INSTALLS = new Set(["codex-cli", ANTIGRAVITY]);

const keepsAccounts = (id: string) => ACCOUNT_CLIS.some((cli) => cli === id);

/** Show why a change did not happen. */
function showError(error: unknown) {
  toast.error(msg(accountErrorKey(error instanceof Error ? error.message : "")));
}

/** Whether an account is signed in; `null` when its CLI gives no answer. */
function SignInState({ signedIn, ready }: { signedIn: boolean | null; ready: boolean }) {
  // Such a CLI can still work, because it has models.
  if (ready && !signedIn)
    return <StatusPill tone="success">{msg("local_providers.state.ready")}</StatusPill>;
  return (
    <StatusPill tone={signedIn === null ? "cancelled" : signedIn ? "success" : "paused"}>
      {msg(
        signedIn === null
          ? "cli_accounts.status_unknown"
          : signedIn
            ? "localUsage.setup.status.signed_in"
            : "settings.account.signed_out",
      )}
    </StatusPill>
  );
}

// T3 gives its mark as this English text.
const EARLY_ACCESS = "Early Access";
// The picker of an account with no color starts here.
const START_COLOR = "#4f7cac";

/** The color of an account: the system's color picker, and a way back to no color. */
function AccountColor({
  name,
  color,
  onColor,
}: {
  name: string;
  color: string | null;
  onColor: (color: string | null) => void;
}) {
  return (
    <>
      {color && (
        <TooltipButton tooltip={msg("cli_accounts.color_remove")} side="top">
          <Button
            variant="ghost"
            size="icon-sm"
            className="text-muted-foreground hover:text-foreground"
            aria-label={`${name}: ${msg("cli_accounts.color_remove")}`}
            onClick={() => onColor(null)}
          >
            <X className="size-4" aria-hidden />
          </Button>
        </TooltipButton>
      )}
      <TooltipButton tooltip={msg("cli_accounts.color")} side="top">
        <Button
          asChild
          variant="ghost"
          size="icon-sm"
          aria-label={`${name}: ${msg("cli_accounts.color")}`}
          className="relative text-muted-foreground focus-within:ring-[3px] focus-within:ring-ring/50 hover:text-foreground"
        >
          <label>
            <Palette className="size-4" aria-hidden />
            <input
              type="color"
              aria-label={`${name}: ${msg("cli_accounts.color")}`}
              value={color ?? START_COLOR}
              onChange={(event) => onColor(event.target.value)}
              className="absolute inset-0 size-full cursor-pointer opacity-0"
            />
          </label>
        </Button>
      </TooltipButton>
    </>
  );
}

/** What only an agent of the ACP protocol has: a page that it asks to open, and its model servers. */
function AcpAgentExtras({ engine }: { engine: EngineAccountInfo }) {
  const row = useLiveEngineAccount(engine.account, engine) ?? engine;
  return (
    <>
      <AgentSignInAddress account={row} />
      {/* Null, while the engine asks the agent again after a change, must not close the open list. */}
      <PairedMay call="POST /local/engine/v1/providers/modelServers">
        {row.takesModelServers !== false && <AgentModelServers account={row.account} />}
      </PairedMay>
    </>
  );
}

/** One account: its state, its sign-in and the changes it takes. */
function AccountRow({
  provider,
  account,
  accounts,
  engine,
  onColor,
  startSignIn,
  onMove,
  onDrop,
}: {
  provider: HostCliProvider;
  account: CliAccount;
  /** Every account of the CLI. */
  accounts: CliAccount[];
  /** The engine's row of the account; undefined while the engine does not know it. */
  engine: EngineAccountInfo | undefined;
  onColor: (color: string | null) => void;
  /** Opens the sign-in at once, for an account that was just added. */
  startSignIn: boolean;
  /** Move the account up (-1) or down (1) in the order. */
  onMove: (by: -1 | 1) => void;
  onDrop: () => void;
}) {
  const first = account.id === FIRST_ACCOUNT;
  const { refused, locked } = useCliPolicy(provider.id);
  const single = !keepsAccounts(provider.id);
  // The plain id names the only sign-in of such a CLI; "id@first" is not one.
  const login = single ? provider.id : accountLogin(provider.id, account.id);
  const number = cliAccountNumber(account, accounts);
  const paired = usePairedBrowser();
  // Undefined while the CLI is asked; null when it gives no answer.
  const [asked, setSignedIn] = React.useState<boolean | null | undefined>(undefined);
  // Only the owner's window may ask the CLI. A paired browser knows what the engine knows.
  const signedIn = paired ? engine && ENGINE_SIGN_IN[engine.signIn] : asked;
  // Only the answer about a CLI with one account says these two.
  const [own, setOwn] = React.useState({ ready: false, signOut: false });
  const [checks, setChecks] = React.useState(0);
  const [mode, setMode] = React.useState<"view" | "sign-in">(startSignIn ? "sign-in" : "view");
  const [busy, setBusy] = React.useState(false);
  const running = React.useRef(false);
  const rowRef = React.useRef<HTMLDivElement>(null);
  const controls = useDragControls();
  // The first account is the CLI's own sign-in, which has its own sign-out.
  const ownSignOut = useCliSignOut(first ? (TERMINAL_CLIS[provider.id] ?? null) : null);
  // A sign-in that just ended in this row, whose email is not known yet.
  const justSignedIn = React.useRef(false);
  const accountsRef = React.useRef(accounts);
  React.useEffect(() => {
    accountsRef.current = accounts;
  }, [accounts]);

  const askAgain = () => {
    setSignedIn(undefined);
    setChecks((n) => n + 1);
  };
  /** Close the sign-in; the focus in it goes to the row, not to the page. */
  const backToView = () => {
    const at = document.activeElement;
    if (!at || at === document.body || rowRef.current?.contains(at)) rowRef.current?.focus();
    setMode("view");
  };

  React.useEffect(() => {
    if (paired) return;
    let active = true;
    if (single) {
      void providerSignIn(provider.id).then((state) => {
        if (!active) return;
        setSignedIn(state.signedIn);
        setOwn(state);
      });
      return () => {
        active = false;
      };
    }
    void cliAccountStatus(provider.id, account.id)
      .catch(() => null)
      .then((state) => {
        if (!active) return;
        setSignedIn(state && state.signed_in);
        if (!justSignedIn.current || !state?.signed_in) return;
        justSignedIn.current = false;
        const { name: email } = state;
        if (email && accountsRef.current.some((row) => row.id !== account.id && row.name === email))
          toast.info(msg("cli_accounts.duplicate", { name: email }));
      });
    return () => {
      active = false;
    };
  }, [provider.id, account.id, single, checks, paired]);

  // The CLI providers tab signs the CLI's own account in and out too. The old state shows until the new one is here.
  React.useEffect(() => {
    const onChange = (event: Event) => {
      const changed = (event as CustomEvent<string | undefined>).detail;
      if (!changed || changed === provider.id) setChecks((n) => n + 1);
    };
    window.addEventListener(ACCOUNTS_CHANGED_EVENT, onChange);
    return () => window.removeEventListener(ACCOUNTS_CHANGED_EVENT, onChange);
  }, [provider.id]);

  const run = async (action: () => Promise<void>) => {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    try {
      await action();
    } catch (error) {
      showError(error);
      askAgain();
    } finally {
      running.current = false;
      setBusy(false);
    }
  };

  const signOut = () => {
    // Antigravity's first account keeps the sign-out of its terminal CLI.
    if (first && TERMINAL_CLIS[provider.id]) return void ownSignOut.signOut();
    void run(async () => {
      if (first) {
        await signOutProvider(provider.id);
        setOwn({ ready: false, signOut: false });
      } else await signOutCliAccount(provider.id, account.id);
      setSignedIn(false);
      if (single) announceChange();
    });
  };
  // A CLI that is ready but does not say who is signed in can still sign in to another account.
  const offersSignIn = !paired && !refused && (signedIn === false || signedIn === null);
  const maySignOut = !paired && signedIn !== undefined && signedIn !== false;
  // Many registry agents never say whether they are signed in, but they can sign out.
  const offersSignOut = single
    ? (maySignOut && own.signOut) || (signedIn === true && Boolean(TERMINAL_CLIS[provider.id]))
    : maySignOut;

  return (
    <MovableRow
      opens
      value={account.id}
      dragListener={false}
      dragControls={controls}
      layout="position"
      onDragEnd={onDrop}
      data-account={account.id}
      aria-current={accounts.length > 1 && account.default ? "true" : undefined}
    >
      <div ref={rowRef} tabIndex={-1} className="flex flex-col gap-2 py-2">
        <div className="flex min-w-0 items-center gap-2.5">
          {accounts.length > 1 && !locked && !paired && (
            <TooltipButton tooltip={msg("cli_accounts.order_hint")} side="top">
              <button
                type="button"
                aria-label={`${number}: ${msg("agent.pending.drag")}`}
                aria-keyshortcuts="Alt+ArrowUp Alt+ArrowDown"
                onPointerDown={(event) => controls.start(event)}
                onKeyDown={(event) => {
                  if (!event.altKey || (event.key !== "ArrowUp" && event.key !== "ArrowDown"))
                    return;
                  event.preventDefault();
                  onMove(event.key === "ArrowUp" ? -1 : 1);
                }}
                className="group/btn flex h-7 w-4 shrink-0 cursor-grab touch-none items-center justify-center rounded-md text-muted-foreground outline-none transition-colors duration-150 ease-out hover:bg-accent hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring/50 active:cursor-grabbing motion-reduce:transition-none [@media(pointer:coarse)]:min-h-[44px] [@media(pointer:coarse)]:min-w-[44px]"
              >
                <DotsSixVertical className="size-3.5" aria-hidden />
              </button>
            </TooltipButton>
          )}
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-1.5">
              {engine?.color && <ColorDot color={engine.color} />}
              <p className={SETTINGS_TITLE_CLASS}>{number}</p>
              {engine?.mark && (
                <StatusPill tone="pending">
                  <bdi>
                    {engine.mark === EARLY_ACCESS
                      ? msg("cli_accounts.early_access")
                      : engine.mark}
                  </bdi>
                </StatusPill>
              )}
            </div>
            {account.name && (
              <p
                className="truncate text-xs text-muted-foreground rtl:text-right"
                dir="auto"
                title={account.name}
              >
                {account.name}
              </p>
            )}
            {/* The line keeps its height while the CLI is asked, so the list does not jump. */}
            <div
              className="flex min-h-4 items-center gap-1.5 text-xs text-muted-foreground"
              role="status"
            >
              {signedIn !== undefined ? (
                <SignInState signedIn={signedIn} ready={own.ready} />
              ) : (
                <>
                  <Bone className="size-1.5 rounded-none" />
                  <TextBone>{msg("localUsage.setup.status.signed_in")}</TextBone>
                </>
              )}
              {account.paused && <span>· {msg("cli_accounts.paused")}</span>}
            </div>
            {[engine?.folders?.home, engine?.folders?.shadowHome].map(
              (folder) =>
                folder && (
                  <p
                    key={folder}
                    className="truncate font-mono text-xs text-muted-foreground rtl:text-right"
                    dir="ltr"
                    title={folder}
                  >
                    {folder}
                  </p>
                ),
            )}
            {engine?.installedVersion &&
              engine.version &&
              engine.installedVersion !== engine.version && (
                <p className="text-xs text-muted-foreground">
                  {formatMsg("cli_accounts.old_version_runs", {
                    installed: engine.installedVersion,
                    running: engine.version,
                  })}
                </p>
              )}
          </div>
          {mode === "view" && engine && (
            <PairedFields call="POST /local/engine/v1/providers/setColor">
              <AccountColor name={number} color={engine.color ?? null} onColor={onColor} />
            </PairedFields>
          )}
          {mode === "view" && signedIn === undefined && !paired && <IconButtonBone />}
          {mode === "view" && offersSignIn && (
            <TooltipButton tooltip={msg("local_providers.wizard.step.sign_in")} side="top">
              <Button
                variant="ghost"
                size="icon-sm"
                className="text-muted-foreground hover:text-foreground"
                aria-label={msg("local_providers.wizard.step.sign_in")}
                onClick={() => setMode("sign-in")}
              >
                <SignIn className="size-4" aria-hidden />
              </Button>
            </TooltipButton>
          )}
          {mode === "view" && offersSignOut && (
            <TooltipButton tooltip={msg("localUsage.signOut")} side="top">
              <Button
                variant="ghost"
                size="icon-sm"
                className="text-muted-foreground hover:text-foreground"
                aria-label={msg("localUsage.signOut")}
                disabled={busy || ownSignOut.pending}
                onClick={signOut}
              >
                <SignOut className="size-4" aria-hidden />
              </Button>
            </TooltipButton>
          )}
        </div>
        <p aria-live="polite" className="text-xs text-muted-foreground empty:hidden">
          {ownSignOut.failure}
        </p>
        {engine?.account.startsWith("acp-") && <AcpAgentExtras engine={engine} />}
        {mode === "view" && engine && provider.id === "codex-cli" && (
          <PairedMay call="POST /local/engine/v1/providers/unfinishedSignIns">
            <UnfinishedSignIns account={engine.account} />
          </PairedMay>
        )}
        {mode === "sign-in" && (
          <div className="flex flex-col gap-2">
            <SignInStep
              autoStart
              provider={{
                ...provider,
                // The sign-in needs the account's id: the plain CLI id has no sign-in command.
                id: login,
                label: first ? provider.label : number,
                // The plain command would sign the first account in, so the terminal offers no copy of it.
                login_command: first ? provider.login_command : null,
              }}
              onReady={() => {
                justSignedIn.current = true;
                askAgain();
                backToView();
                // The chat behind Settings offers accounts and Codex models by their sign-in state.
                tellAccountsChanged(login, true);
                // The sign-in can change what the CLI offers.
                if (single) announceChange();
                // The first account is the CLI's own sign-in, which the CLI providers tab shows too.
                const cli = first ? TERMINAL_CLIS[provider.id] : undefined;
                if (cli) void loadLoginFolders(true, [cli]);
              }}
            />
          </div>
        )}
      </div>
    </MovableRow>
  );
}

/** The accounts of one CLI, under its heading, and the way to add one. */
function CliAccountGroup({
  provider,
  accounts: saved,
  heading,
}: {
  provider: HostCliProvider;
  accounts: CliAccount[];
  heading: React.ReactNode;
}) {
  const { refused, locked } = useCliPolicy(provider.id);
  const paired = usePairedBrowser();
  const engine = useEngineAccounts(saved.map((account) => account.id).join(" "));
  const pickColor = async (account: string, color: string | null) => {
    if (!(await engine.setColor(account, color))) toast.error(msg("cli_accounts.color_failed"));
  };
  // The order on the screen while a drag runs, until the saved order comes back.
  const [dragOrder, setDragOrder] = React.useState<string[] | null>(null);
  const [moved, setMoved] = React.useState("");
  const savedIds = saved.map((account) => account.id);
  const sameAccounts =
    dragOrder?.length === savedIds.length && dragOrder.every((id) => savedIds.includes(id));
  const ids = dragOrder && sameAccounts ? dragOrder : savedIds;
  const accounts = ids.flatMap((id) => saved.find((account) => account.id === id) ?? []);
  const firstAccount = accounts.find((account) => account.id === FIRST_ACCOUNT);
  const latest = React.useRef(ids);
  React.useEffect(() => {
    latest.current = ids;
  });
  const savedKey = savedIds.join(" ");
  // The last order sent, until the list shows a new one: a move back must also be saved.
  const sent = React.useRef<string | null>(null);
  const saving = React.useRef(Promise.resolve());
  // The saves on their way. Until the last one ends, a list can still hold an older order.
  const pending = React.useRef(0);
  React.useEffect(() => {
    if (pending.current > 0) return;
    sent.current = null;
    setDragOrder(null);
  }, [savedKey]);
  const commit = (next: string[]) => {
    const key = next.join(" ");
    if (key === (sent.current ?? savedKey)) return;
    sent.current = key;
    pending.current += 1;
    saving.current = saving.current
      .then(() => orderCliAccounts(provider.id, next))
      .catch((error) => {
        showError(error);
        // A later save holds the whole order, so it decides.
        if (pending.current > 1) return;
        sent.current = null;
        setDragOrder(null);
      })
      .finally(() => {
        pending.current -= 1;
      });
  };
  const move = (id: string, by: -1 | 1) => {
    const from = ids.indexOf(id);
    const to = from + by;
    if (to < 0 || to >= ids.length) return;
    const next = ids.filter((other) => other !== id);
    next.splice(to, 0, id);
    setDragOrder(next);
    setMoved(msg("sidebar.chats.moved_position", { position: to + 1, count: next.length }));
    commit(next);
  };
  // The accounts added in this view.
  const [added, setAdded] = React.useState<string[]>([]);
  const adding = React.useRef(false);
  const add = async () => {
    if (adding.current) return;
    adding.current = true;
    try {
      const account = await addCliAccount(provider.id);
      setAdded((before) => [...before, account.id]);
    } catch (error) {
      showError(error);
    } finally {
      adding.current = false;
    }
  };
  return (
    <div role="group" aria-label={provider.name} className="flex flex-col">
      <div className="flex items-center gap-2.5">
        {heading}
        {provider.installed && keepsAccounts(provider.id) && !refused && !locked && !paired && (
          <TooltipButton tooltip={msg("cli_accounts.add")} side="top">
            <Button
              variant="ghost"
              size="icon-sm"
              className="text-muted-foreground hover:text-foreground"
              aria-label={msg("cli_accounts.add")}
              onClick={() => void add()}
            >
              <Plus className="size-4" aria-hidden />
            </Button>
          </TooltipButton>
        )}
      </div>
      {locked && <ManagedNote policy={locked} className="ps-7 pt-2" />}
      <Reorder.Group
        axis="y"
        values={ids}
        onReorder={setDragOrder}
        className="flex flex-col divide-y divide-border/60 ps-7"
      >
        <RowPresence>
          {accounts.map((account) => (
            <AccountRow
              key={account.id}
              provider={provider}
              account={account}
              accounts={accounts}
              engine={engine.rows.find((row) => row.account === engineAccountId(provider.id, account.id))}
              onColor={(color) => void pickColor(engineAccountId(provider.id, account.id), color)}
              startSignIn={added.includes(account.id)}
              onMove={(by) => move(account.id, by)}
              onDrop={() => commit(latest.current)}
            />
          ))}
        </RowPresence>
      </Reorder.Group>
      {ENGINE_INSTALLS.has(provider.id) && engine.rows.length > 0 && (
        <RemoveEngineInstall account={engineAccountId(provider.id)} label={provider.label ?? provider.name} />
      )}
      {provider.id === "opencode" && firstAccount && accounts.length > 1 && (
        <p className="ps-7 text-xs text-muted-foreground">
          {msg("cli_accounts.opencode_first", { name: cliAccountNumber(firstAccount, accounts) })}
        </p>
      )}
      <span role="status" aria-live="polite" className="sr-only">
        {moved}
      </span>
    </div>
  );
}

/** What the skeleton of an account row needs, kept on this device without the email. */
interface AccountShape {
  named: boolean;
}

const accountsKey = (id: string) => `cli-accounts:${id}`;
// Every CLI has at least its own account.
const ONE_ACCOUNT: AccountShape[] = [{ named: true }];
// A CLI with one account gives no email.
const SINGLE_ACCOUNT: AccountShape[] = [{ named: false }];

/** The bones of a CLI's accounts, as many as it last had; nothing for a CLI that shows none. */
export function CliAccountsSkeleton({ id, wait = null }: { id: string; wait?: Wait | null }) {
  const known = useLayoutHint<AccountShape[]>(accountsKey(id));
  const several = keepsAccounts(id);
  const accounts = known ?? (several ? ONE_ACCOUNT : SINGLE_ACCOUNT);
  if (!accounts.length) return null;
  return (
    <div className="relative flex flex-col">
      <WaitProgress floating wait={wait} label={msg("share.loading")} />
      <div className="flex items-center gap-2.5">
        <div className="min-w-0 flex-1">
          <SettingsHeading icon={IconBone}>
            <TextBone>{msg("cli_accounts.title")}</TextBone>
          </SettingsHeading>
        </div>
        {several && <IconButtonBone />}
      </div>
      <div className="flex flex-col divide-y divide-border/60 ps-7">
        {accounts.map((account, index) => (
          <div key={index} className="flex min-w-0 items-center gap-2.5 py-2">
            {accounts.length > 1 && (
              <span className="flex h-7 w-4 shrink-0 items-center justify-center any-pointer-coarse:size-[44px]">
                <IconBone className="size-3.5" />
              </span>
            )}
            <div className="min-w-0 flex-1">
              <p className={SETTINGS_TITLE_CLASS}>
                <TextBone>{msg("cli_accounts.number", { n: index + 1 })}</TextBone>
              </p>
              {account.named && (
                <p className="truncate text-xs">
                  <TextBone>{"account@example.com"}</TextBone>
                </p>
              )}
              <div className="flex min-h-4 items-center gap-1.5 text-xs">
                <Bone className="size-1.5 rounded-none" />
                <TextBone>{msg("localUsage.setup.status.signed_in")}</TextBone>
              </div>
            </div>
            <IconButtonBone />
          </div>
        ))}
      </div>
      {id === "opencode" && accounts.length > 1 && (
        <p className="ps-7 text-xs">
          <TextBone>
            {msg("cli_accounts.opencode_first", { name: msg("cli_accounts.number", { n: 1 }) })}
          </TextBone>
        </p>
      )}
    </div>
  );
}

/** The row of a CLI that keeps one account: its own sign-in. */
const OWN_ACCOUNT: CliAccount[] = [{ id: FIRST_ACCOUNT, name: "", default: true, paused: false }];

/** Settings → CLI providers on the Mac app: the accounts of one CLI or provider. */
export function CliAccountsSection({ providerId }: { providerId: string }) {
  const { data, error: accountsFailed, reload: reloadAccounts } = useCliAccounts();
  const { providers, error: providersFailed, reload: reloadProviders } = useHostCliProviders();
  const several = keepsAccounts(providerId);
  // The account list says nothing about a CLI with one account.
  const error = (several && accountsFailed) || providersFailed;
  const groups = (providers ?? []).flatMap((provider) => {
    if (provider.id !== providerId) return [];
    const accounts = several ? data?.accounts[provider.id] : OWN_ACCOUNT;
    const kept = accounts && (provider.installed || (several && accounts.length > 1));
    return kept ? [{ provider, accounts }] : [];
  });
  const loaded = Boolean((!several || data) && providers);
  const shown = groups[0]?.accounts;
  React.useEffect(() => {
    if (!loaded) return;
    const shapes = (shown ?? []).map(
      (account): AccountShape => ({
        named: Boolean(account.name),
      }),
    );
    rememberLayout(accountsKey(providerId), shapes);
  }, [loaded, shown, providerId]);
  // The time of a provider list that another view began to load says nothing about this wait.
  const [joined] = React.useState(providersLoading);
  const wait = useWait({
    key: "cli-accounts",
    active: !loaded && !error,
    failed: error || joined,
  });
  if (!loaded && !error)
    return (
      <SkeletonStatus>
        <CliAccountsSkeleton id={providerId} wait={wait} />
      </SkeletonStatus>
    );
  if (!groups.length && !error) return null;
  const heading = (
    <div className="min-w-0 flex-1">
      <SettingsHeading id="cli-accounts-title" icon={UserCircle}>
        {msg("cli_accounts.title")}
      </SettingsHeading>
    </div>
  );
  return (
    <section aria-labelledby="cli-accounts-title" className="flex flex-col gap-4">
      {!groups.length && heading}
      {error && (
        <div role="alert" className="flex items-center gap-2 text-sm text-destructive">
          {msg("cli_accounts.load_failed")}
          <Button
            variant="ghost"
            size="xs"
            onClick={() => {
              reloadAccounts();
              reloadProviders();
            }}
          >
            {msg("local_providers.retry")}
          </Button>
        </div>
      )}
      {groups.map(({ provider, accounts }) => (
        <CliAccountGroup
          key={provider.id}
          provider={provider}
          accounts={accounts}
          heading={heading}
        />
      ))}
    </section>
  );
}
