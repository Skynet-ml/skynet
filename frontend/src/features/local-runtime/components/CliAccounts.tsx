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
  PencilSimple,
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
import { Input } from "@/shared/ui/primitives/input";
import { SETTINGS_DESCRIPTION_CLASS, SettingsHeading } from "@/shared/ui/settings-row";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import {
  accountLogin,
  addCliAccount,
  cliAccountName,
  cliAccountSignedIn,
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

const NAME_MAX_LENGTH = 64;

/** Show why a change did not happen. */
function showError(error: unknown) {
  toast.error(msg(accountErrorKey(error instanceof Error ? error.message : "")));
}

/** The name field of a new or renamed account. */
function NameForm({
  initial = "",
  note,
  submitLabel,
  inputRef,
  onSubmit,
  onCancel,
}: {
  initial?: string;
  note?: string;
  submitLabel: string;
  inputRef?: React.Ref<HTMLInputElement>;
  /** Rejects when the backend refuses the name; the form stays open then. */
  onSubmit: (name: string) => Promise<void>;
  onCancel: () => void;
}) {
  const [name, setName] = React.useState(initial);
  const [busy, setBusy] = React.useState(false);
  const noteId = React.useId();
  return (
    <form
      className="flex min-w-0 flex-1 flex-col gap-2 py-1"
      onSubmit={(event) => {
        event.preventDefault();
        setBusy(true);
        onSubmit(name.trim())
          .catch(showError)
          .finally(() => setBusy(false));
      }}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        // Escape leaves the form, not the settings dialog.
        event.preventDefault();
        event.stopPropagation();
        onCancel();
      }}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <Input
          ref={inputRef}
          autoFocus
          dir="auto"
          value={name}
          maxLength={NAME_MAX_LENGTH}
          aria-label={msg("cli_accounts.name_label")}
          placeholder={msg("cli_accounts.name_label")}
          aria-describedby={note ? noteId : undefined}
          className="h-8 min-w-32 flex-1"
          onChange={(event) => setName(event.target.value)}
        />
        <Button type="submit" size="sm" disabled={busy || !name.trim()}>
          {submitLabel}
        </Button>
        <Button type="button" variant="ghost" size="sm" onClick={onCancel}>
          {msg("local_providers.wizard.cancel")}
        </Button>
      </div>
      {note && (
        <p id={noteId} className={SETTINGS_DESCRIPTION_CLASS}>
          {note}
        </p>
      )}
    </form>
  );
}

/** One account: its state, its sign-in and the changes it takes. */
function AccountRow({
  provider,
  account,
  startSignIn,
  onRemoved,
}: {
  provider: HostCliProvider;
  account: CliAccount;
  /** Opens the sign-in at once, for an account that was just added. */
  startSignIn: boolean;
  onRemoved: () => void;
}) {
  const first = account.id === FIRST_ACCOUNT;
  const name = cliAccountName(account);
  // Undefined while the CLI is asked; null when it gives no answer.
  const [signedIn, setSignedIn] = React.useState<boolean | null | undefined>(undefined);
  const [checks, setChecks] = React.useState(0);
  const [mode, setMode] = React.useState<"view" | "rename" | "sign-in">(startSignIn ? "sign-in" : "view");
  const [removing, setRemoving] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const running = React.useRef(false);
  const rowRef = React.useRef<HTMLLIElement>(null);
  const triggerRef = React.useRef<HTMLButtonElement>(null);
  const nameRef = React.useRef<HTMLInputElement>(null);

  const askAgain = () => {
    setSignedIn(undefined);
    setChecks((n) => n + 1);
  };
  /** Close the name field or the sign-in; the focus in it goes to the row's menu, not to the page. */
  const backToView = () => {
    const at = document.activeElement;
    if (!at || at === document.body || rowRef.current?.contains(at)) triggerRef.current?.focus();
    setMode("view");
  };

  React.useEffect(() => {
    let active = true;
    void cliAccountSignedIn(provider.id, account.id)
      .catch(() => null)
      .then((state) => {
        if (active) setSignedIn(state);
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
  const facts = [
    account.default && msg("billing.payment_methods.default"),
    account.paused && msg("cli_accounts.paused"),
    status,
  ].filter(Boolean);

  return (
    <RemovableRow ref={rowRef} className="flex flex-col gap-2 py-2" data-account={account.id}>
      <div className="flex min-w-0 items-center gap-2.5">
        {mode === "rename" ? (
          <NameForm
            inputRef={nameRef}
            initial={account.name}
            submitLabel={msg("local_providers.wizard.save")}
            onSubmit={async (next) => {
              await updateCliAccount(provider.id, account.id, { name: next });
              backToView();
            }}
            onCancel={backToView}
          />
        ) : (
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
        )}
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
              // The rename field and the sign-in take the focus; the menu must not take it back.
              if (mode !== "view") event.preventDefault();
              if (mode === "rename") nameRef.current?.focus();
            }}
          >
            <DropdownMenuItem onSelect={() => setMode("rename")}>
              <PencilSimple aria-hidden />
              {msg("datasets.action.rename")}
            </DropdownMenuItem>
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
      {mode === "sign-in" && (
        <div className="flex flex-col gap-2">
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
              askAgain();
              backToView();
              // The chat behind Settings offers accounts and Codex models by their sign-in state.
              tellAccountsChanged(accountLogin(provider.id, account.id), true);
              // The first account is the CLI's own sign-in, which the CLI providers tab shows too.
              const cli = first ? TERMINAL_CLIS[provider.id] : undefined;
              if (cli) void loadLoginFolders(true, [cli]);
            }}
          />
          <Button variant="ghost" size="xs" className="w-fit" onClick={backToView}>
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
  const [adding, setAdding] = React.useState(false);
  const [added, setAdded] = React.useState<string | null>(null);
  const addRef = React.useRef<HTMLButtonElement>(null);
  // What closes and leaves the focus to the Add button: a removed account's id, or "" for the name form.
  const closing = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (closing.current === null || adding || accounts.some((row) => row.id === closing.current)) return;
    closing.current = null;
    addRef.current?.focus();
  }, [adding, accounts]);
  return (
    <div role="group" aria-label={provider.name} className="flex flex-col">
      <div className="flex items-start gap-2.5">
        {heading}
        {provider.installed && !adding && (
          <TooltipButton tooltip={msg("cli_accounts.add")} side="top">
            <Button
              ref={addRef}
              variant="ghost"
              size="icon-sm"
              className="text-muted-foreground hover:text-foreground"
              aria-label={msg("cli_accounts.add")}
              onClick={() => setAdding(true)}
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
            startSignIn={account.id === added}
            onRemoved={() => {
              closing.current = account.id;
            }}
          />
        ))}
        {adding && (
          <li key="add" className="flex py-2">
            <NameForm
              note={msg("cli_accounts.add_note")}
              submitLabel={msg("cli_accounts.add")}
              onSubmit={async (name) => {
                const account = await addCliAccount(provider.id, name);
                setAdded(account.id);
                setAdding(false);
              }}
              onCancel={() => {
                closing.current = "";
                setAdding(false);
              }}
            />
          </li>
        )}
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
