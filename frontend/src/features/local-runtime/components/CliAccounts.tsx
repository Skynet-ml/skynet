"use client";

/*
 * The accounts of Claude Code and Codex on this Mac, in Settings → CLI providers.
 * Each account signs in through the CLI's own login in the shared sign-in
 * terminal; Skynet never sees or copies a credential.
 */

import * as React from "react";
import { toast } from "react-toastify";
import { loadLoginFolders } from "@/features/local-usage";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import {
  DotsThree,
  Pause,
  Play,
  Plus,
  SignIn,
  SignOut,
  Star,
  Trash,
  UserCircle,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { SETTINGS_DESCRIPTION_CLASS, SettingsHeading } from "@/shared/ui/settings-row";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import {
  accountLogin,
  addCliAccount,
  cliAccountName,
  cliAccountSignedIn,
  cliAccountStatus,
  removeCliAccount,
  signOutCliAccount,
  updateCliAccount,
  useCliAccounts,
} from "../hooks/use-cli-accounts";
import { useHostCliProviders } from "../hooks/use-host-cli-providers";
import type { HostCliProvider } from "../lib/add-provider";
import {
  ACCOUNTS_CHANGED_EVENT,
  FIRST_ACCOUNT,
  accountErrorKey,
  type CliAccount,
  tellAccountsChanged,
} from "../lib/cli-accounts";
import { SignInStep, TERMINAL_CLIS } from "./ProviderSetup";

/** Show why a change did not happen. */
function showError(error: unknown) {
  toast.error(msg(accountErrorKey(error instanceof Error ? error.message : "")));
}

/** One account: its state, its sign-in and the changes it takes. */
function AccountRow({
  provider,
  account,
  accounts,
  startSignIn,
  onRemoved,
}: {
  provider: HostCliProvider;
  account: CliAccount;
  /** Every account of the CLI. */
  accounts: CliAccount[];
  /** Opens the sign-in at once, for an account that was just added. */
  startSignIn: boolean;
  onRemoved: () => void;
}) {
  const first = account.id === FIRST_ACCOUNT;
  const name = cliAccountName(account, accounts);
  // Undefined while the CLI is asked; null when it gives no answer.
  const [signedIn, setSignedIn] = React.useState<boolean | null | undefined>(undefined);
  const [checks, setChecks] = React.useState(0);
  const [mode, setMode] = React.useState<"view" | "sign-in">(startSignIn ? "sign-in" : "view");
  const [removing, setRemoving] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const running = React.useRef(false);
  const rowRef = React.useRef<HTMLLIElement>(null);
  const triggerRef = React.useRef<HTMLButtonElement>(null);
  // The menu can go away while it has the focus. Its cleanup runs before the DOM removal, so the row
  // takes the focus. When the whole row goes away, `rowRef` is already empty.
  const menuRef = React.useCallback(
    (menu: HTMLDivElement) => () => {
      if (menu.contains(document.activeElement)) rowRef.current?.focus();
    },
    [],
  );
  // A sign-in that just ended in this row, whose email is not known yet.
  const justSignedIn = React.useRef(false);
  // An account that signed in once in this view stays when a later sign-in is cancelled.
  const signedOnce = React.useRef(false);
  const accountsRef = React.useRef(accounts);
  React.useEffect(() => {
    accountsRef.current = accounts;
  }, [accounts]);

  const askAgain = () => {
    setSignedIn(undefined);
    setChecks((n) => n + 1);
  };
  /** Close the sign-in; the focus in it goes to the row's menu, not to the page. */
  const backToView = () => {
    const at = document.activeElement;
    if (!at || at === document.body || rowRef.current?.contains(at)) triggerRef.current?.focus();
    setMode("view");
  };

  React.useEffect(() => {
    let active = true;
    void cliAccountStatus(provider.id, account.id)
      .catch(() => null)
      .then((state) => {
        if (!active) return;
        setSignedIn(state && state.signed_in);
        if (state?.signed_in) signedOnce.current = true;
        if (!justSignedIn.current || !state?.signed_in) return;
        justSignedIn.current = false;
        const { name: email } = state;
        if (email && accountsRef.current.some((row) => row.id !== account.id && row.name === email))
          toast.info(msg("cli_accounts.duplicate", { name: email }));
      });
    return () => {
      active = false;
    };
  }, [provider.id, account.id, checks]);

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
      // A change can fail halfway, for example a removal after the sign-out.
      askAgain();
    } finally {
      running.current = false;
      setBusy(false);
    }
  };

  /** Leave the sign-in. An account that was just added and never signed in goes away again. */
  const cancelSignIn = () => {
    if (!startSignIn || account.default || signedOnce.current) return backToView();
    void run(async () => {
      // The browser can end the sign-in just before the click, and a signed-in account must stay.
      if ((await cliAccountSignedIn(provider.id, account.id)) !== false) {
        askAgain();
        backToView();
        return;
      }
      await removeCliAccount(provider.id, account.id);
      onRemoved();
    });
  };

  const status =
    signedIn === undefined
      ? null
      : msg(
          signedIn === null
            ? "cli_accounts.status_unknown"
            : signedIn
              ? "localUsage.setup.status.signed_in"
              : "settings.account.signed_out",
        );
  const hasActions = !first || !account.default || signedIn !== true;
  const facts = [
    account.default && msg("billing.payment_methods.default"),
    account.paused && msg("cli_accounts.paused"),
    status,
  ].filter(Boolean);

  return (
    <RemovableRow
      ref={rowRef}
      tabIndex={-1}
      className="flex flex-col gap-2 py-2"
      data-account={account.id}
    >
      <div className="flex min-w-0 items-center gap-2.5">
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm rtl:text-right" dir="auto" title={name}>
            {name}
          </p>
          {/* The line keeps its height while the CLI is asked, so the list does not jump. */}
          <p className="min-h-4 text-xs text-muted-foreground" role="status">
            {facts.join(" · ")}
          </p>
          {account.paused && <p className={SETTINGS_DESCRIPTION_CLASS}>{msg("cli_accounts.paused_hint")}</p>}
        </div>
        {mode === "view" && signedIn === false && (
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
        {/* The CLI's own account can have no action left: signed in, and the default. */}
        {hasActions && (
          <div ref={menuRef} className="shrink-0">
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                {/* Not disabled during a change: a disabled button loses the keyboard focus. */}
                <Button
                  ref={triggerRef}
                  variant="ghost"
                  size="icon-sm"
                  className="text-muted-foreground hover:text-foreground"
                  aria-label={msg("cli_accounts.actions", { name })}
                >
                  <DotsThree aria-hidden />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent
                align="end"
                onCloseAutoFocus={(event) => {
                  // The sign-in takes the focus; the menu must not take it back.
                  if (mode !== "view") return event.preventDefault();
                  // The open menu went away together with its button.
                  if (triggerRef.current) return;
                  event.preventDefault();
                  rowRef.current?.focus();
                }}
              >
                {!account.default && !account.paused && (
                  <DropdownMenuItem
                    onSelect={() => void run(() => updateCliAccount(provider.id, account.id, { default: true }))}
                  >
                    <Star aria-hidden />
                    {msg("cli_accounts.make_default")}
                  </DropdownMenuItem>
                )}
                {!account.default && (
                  <DropdownMenuItem
                    onSelect={() => void run(() => updateCliAccount(provider.id, account.id, { paused: !account.paused }))}
                  >
                    {account.paused ? <Play aria-hidden /> : <Pause aria-hidden />}
                    {msg(account.paused ? "optimization.resume" : "optimization.pause")}
                  </DropdownMenuItem>
                )}
                {signedIn !== true && (
                  <DropdownMenuItem onSelect={() => setMode("sign-in")}>
                    <SignIn aria-hidden />
                    {msg("local_providers.wizard.step.sign_in")}
                  </DropdownMenuItem>
                )}
                {/* The CLI providers tab signs the CLI's own account out. */}
                {!first && signedIn !== false && (
                  <DropdownMenuItem
                    onSelect={() =>
                      void run(async () => {
                        await signOutCliAccount(provider.id, account.id);
                        setSignedIn(false);
                      })
                    }
                  >
                    <SignOut aria-hidden />
                    {msg("localUsage.signOut")}
                  </DropdownMenuItem>
                )}
                {!first && !account.default && (
                  <DropdownMenuItem
                    className="text-destructive data-[highlighted]:bg-destructive/10"
                    onSelect={() => setRemoving(true)}
                  >
                    <Trash aria-hidden />
                    {msg("local_providers.remove")}
                  </DropdownMenuItem>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        )}
      </div>
      {mode === "sign-in" && (
        <div className="flex flex-col gap-2">
          {startSignIn && (
            <p className={SETTINGS_DESCRIPTION_CLASS}>{msg("cli_accounts.add_note")}</p>
          )}
          <SignInStep
            provider={{
              ...provider,
              // The sign-in needs the account's id: the plain CLI id has no sign-in command.
              id: accountLogin(provider.id, account.id),
              label: first ? provider.label : name,
              // The plain command would sign the first account in, so the terminal offers no copy of it.
              login_command: first ? provider.login_command : null,
            }}
            onReady={() => {
              justSignedIn.current = true;
              signedOnce.current = true;
              askAgain();
              backToView();
              // The chat behind Settings offers accounts and Codex models by their sign-in state.
              tellAccountsChanged(accountLogin(provider.id, account.id), true);
              // The first account is the CLI's own sign-in, which the CLI providers tab shows too.
              const cli = first ? TERMINAL_CLIS[provider.id] : undefined;
              if (cli) void loadLoginFolders(true, [cli]);
            }}
          />
          <Button variant="ghost" size="xs" className="w-fit" onClick={cancelSignIn}>
            {msg("local_providers.wizard.cancel")}
          </Button>
        </div>
      )}
      <ConfirmDialog
        open={removing}
        onOpenChange={setRemoving}
        title={msg("cli_accounts.remove_title", { name })}
        description={msg("cli_accounts.remove_body", { cli: provider.name })}
        confirmLabel={msg("local_providers.remove")}
        cancelLabel={msg("local_providers.wizard.cancel")}
        variant="danger"
        pending={busy}
        onConfirm={() =>
          void run(async () => {
            await removeCliAccount(provider.id, account.id);
            onRemoved();
            setRemoving(false);
          })
        }
      />
    </RemovableRow>
  );
}

/** The accounts of one CLI, under its heading, and the way to add one. */
function CliAccountGroup({
  provider,
  accounts,
  heading,
}: {
  provider: HostCliProvider;
  accounts: CliAccount[];
  heading: React.ReactNode;
}) {
  // The accounts added in this view.
  const [added, setAdded] = React.useState<string[]>([]);
  const adding = React.useRef(false);
  const addRef = React.useRef<HTMLButtonElement>(null);
  // A removed account's id: its row leaves the focus to the Add button.
  const closing = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (closing.current === null || accounts.some((row) => row.id === closing.current)) return;
    closing.current = null;
    addRef.current?.focus();
  }, [accounts]);
  const add = async () => {
    if (adding.current) return;
    adding.current = true;
    try {
      const account = await addCliAccount(provider.id);
      setAdded((ids) => [...ids, account.id]);
    } catch (error) {
      showError(error);
    } finally {
      adding.current = false;
    }
  };
  return (
    <div role="group" aria-label={provider.name} className="flex flex-col">
      <div className="flex items-start gap-2.5">
        {heading}
        {provider.installed && (
          <TooltipButton tooltip={msg("cli_accounts.add")} side="top">
            <Button
              ref={addRef}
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
      <RowList className="flex flex-col divide-y divide-border/60 ps-7">
        {accounts.map((account) => (
          <AccountRow
            key={account.id}
            provider={provider}
            account={account}
            accounts={accounts}
            startSignIn={added.includes(account.id)}
            onRemoved={() => {
              closing.current = account.id;
            }}
          />
        ))}
      </RowList>
    </div>
  );
}

/** Settings → CLI providers on the Mac app: several subscriptions of the same CLI. */
export function CliAccountsSection({ providerId }: { providerId: string }) {
  const { data, error: accountsFailed, reload: reloadAccounts } = useCliAccounts();
  const { providers, error: providersFailed, reload: reloadProviders } = useHostCliProviders();
  const error = accountsFailed || providersFailed;
  const groups = (providers ?? []).flatMap((provider) => {
    if (provider.id !== providerId) return [];
    const accounts = data?.accounts[provider.id];
    return accounts && (provider.installed || accounts.length > 1) ? [{ provider, accounts }] : [];
  });
  if (!groups.length && !error) return null;
  const heading = (
    <div className="flex min-w-0 flex-1 flex-col gap-0.5">
      <SettingsHeading id="cli-accounts-title" icon={UserCircle}>
        {msg("cli_accounts.title")}
      </SettingsHeading>
      {/* Under the title, not under its icon, as in a settings row. */}
      <p className={cn(SETTINGS_DESCRIPTION_CLASS, "ps-7")}>{msg("cli_accounts.description")}</p>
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
        <CliAccountGroup key={provider.id} provider={provider} accounts={accounts} heading={heading} />
      ))}
    </section>
  );
}
