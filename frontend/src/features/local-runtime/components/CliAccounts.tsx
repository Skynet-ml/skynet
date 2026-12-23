"use client";

/*
 * The accounts of Claude Code and Codex on this Mac, in Settings → Providers.
 * Each account signs in through the CLI's own login in the shared sign-in
 * terminal; Skynet never sees or copies a credential.
 */

import * as React from "react";
import { toast } from "react-toastify";
import { msg } from "@/shared/lib/messages";
import { modelProviderSlug } from "@/shared/lib/model-provider";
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
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { SETTINGS_DESCRIPTION_CLASS, SettingsHeading } from "@/shared/ui/settings-row";
import {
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
import { FIRST_ACCOUNT, accountErrorKey, type CliAccount } from "../lib/cli-accounts";
import { HostLoginTerminal } from "./HostLoginTerminal";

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
  onSubmit,
  onCancel,
}: {
  initial?: string;
  note?: string;
  submitLabel: string;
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
}: {
  provider: HostCliProvider;
  account: CliAccount;
  /** Opens the sign-in at once, for an account that was just added. */
  startSignIn: boolean;
}) {
  const first = account.id === FIRST_ACCOUNT;
  const name = cliAccountName(account);
  // Undefined while the CLI is asked; null when it gives no answer.
  const [signedIn, setSignedIn] = React.useState<boolean | null | undefined>(undefined);
  const [checks, setChecks] = React.useState(0);
  const [mode, setMode] = React.useState<"view" | "rename" | "sign-in">(startSignIn ? "sign-in" : "view");
  const [removing, setRemoving] = React.useState(false);
  const [busy, setBusy] = React.useState(false);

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

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    try {
      await action();
    } catch (error) {
      showError(error);
    } finally {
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
    <li className="flex flex-col gap-2 py-2" data-account={account.id}>
      <div className="flex min-w-0 items-center gap-2.5">
        {mode === "rename" ? (
          <NameForm
            initial={account.name}
            submitLabel={msg("local_providers.wizard.save")}
            onSubmit={async (next) => {
              await updateCliAccount(provider.id, account.id, { name: next });
              setMode("view");
            }}
            onCancel={() => setMode("view")}
          />
        ) : (
          <div className="min-w-0 flex-1">
            <p className="truncate text-sm" dir="auto" title={name}>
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
          <Button variant="outline" size="xs" onClick={() => setMode("sign-in")}>
            {msg("local_providers.wizard.step.sign_in")}
          </Button>
        )}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="plain" size="icon-sm" disabled={busy} aria-label={msg("cli_accounts.actions", { name })}>
              <DotsThree aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent
            align="end"
            onCloseAutoFocus={(event) => {
              // The rename field and the sign-in take the focus; the menu must not take it back.
              if (mode !== "view") event.preventDefault();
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
            {/* The Usage tab signs the CLI's own account out. */}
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
          <HostLoginTerminal
            provider={
              first
                ? provider
                : // The plain command would sign the first account in, so the terminal offers no copy of it.
                  { ...provider, id: `${provider.id}@${account.id}`, label: name, login_command: null }
            }
            onReady={() => {
              setChecks((n) => n + 1);
              setMode("view");
            }}
          />
          <Button variant="ghost" size="xs" className="w-fit" onClick={() => setMode("view")}>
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
            setRemoving(false);
          })
        }
      />
    </li>
  );
}

/** One CLI with its accounts and the way to add one. */
function CliAccountGroup({ provider, accounts }: { provider: HostCliProvider; accounts: CliAccount[] }) {
  const [adding, setAdding] = React.useState(false);
  const [added, setAdded] = React.useState<string | null>(null);
  return (
    <div role="group" aria-label={provider.name} className="flex flex-col">
      <div className="flex items-center gap-2.5">
        <ProviderLogo slug={modelProviderSlug(`${provider.id}/model`)} size={20} />
        <p className="min-w-0 flex-1 truncate text-sm font-medium">{provider.name}</p>
        {provider.installed && !adding && (
          <Button variant="ghost" size="xs" onClick={() => setAdding(true)}>
            <Plus aria-hidden />
            {msg("cli_accounts.add")}
          </Button>
        )}
      </div>
      <ul className="flex flex-col divide-y divide-border/60 ps-[1.875rem]">
        {accounts.map((account) => (
          <AccountRow key={account.id} provider={provider} account={account} startSignIn={account.id === added} />
        ))}
        {adding && (
          <li className="flex py-2">
            <NameForm
              note={msg("cli_accounts.add_note")}
              submitLabel={msg("cli_accounts.add")}
              onSubmit={async (name) => {
                const account = await addCliAccount(provider.id, name);
                setAdded(account.id);
                setAdding(false);
              }}
              onCancel={() => setAdding(false)}
            />
          </li>
        )}
      </ul>
    </div>
  );
}

/** Settings → Providers on the Mac app: several subscriptions of the same CLI. */
export function CliAccountsSection() {
  const { data, error, reload } = useCliAccounts();
  const { providers } = useHostCliProviders();
  const groups = (providers ?? []).flatMap((provider) => {
    const accounts = data?.accounts[provider.id];
    return accounts && (provider.installed || accounts.length > 1) ? [{ provider, accounts }] : [];
  });
  if (!groups.length && !error) return null;
  return (
    <section aria-labelledby="cli-accounts-title" className="mt-6 flex flex-col gap-4">
      <div className="flex flex-col gap-0.5">
        <SettingsHeading id="cli-accounts-title" icon={UserCircle}>
          {msg("cli_accounts.title")}
        </SettingsHeading>
        <p className={SETTINGS_DESCRIPTION_CLASS}>{msg("cli_accounts.description")}</p>
      </div>
      {error && (
        <div role="alert" className="flex items-center gap-2 text-sm text-destructive">
          {msg("cli_accounts.load_failed")}
          <Button variant="ghost" size="xs" onClick={reload}>
            {msg("local_providers.retry")}
          </Button>
        </div>
      )}
      {groups.map(({ provider, accounts }) => (
        <CliAccountGroup key={provider.id} provider={provider} accounts={accounts} />
      ))}
    </section>
  );
}
