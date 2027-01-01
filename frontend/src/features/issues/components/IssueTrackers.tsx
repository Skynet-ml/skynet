"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { folderName } from "@/features/agent-panel";
import { EngineError, engineCall, useEngineRead } from "@/features/local-engine";
import type {
  IssueTrackerAccount,
  IssueTrackerFolder,
  IssueTrackersApi,
} from "@/features/local-engine/types";
import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { type MessageKey, msg } from "@/shared/lib/messages";
import {
  ArrowSquareOut,
  CaretDown,
  LinkBreak,
  ListChecks,
  PencilSimple,
  Plus,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { LoadingArea } from "@/shared/ui/loading-area";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { IconAction, MenuChoice } from "@/shared/ui/repo-item";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { Skeleton } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { PairedFields } from "@/shared/ui/paired-may";

const LIST_KEY = "settings:issue-trackers";
const readTrackers = timedRead(LIST_KEY, () =>
  engineCall<Awaited<ReturnType<IssueTrackersApi["list"]>>>("issueTrackers", "list"),
);

/** The engine takes no more scopes for one folder. */
const MOST_SCOPES = 250;

const FIELD_NAMES: Record<string, MessageKey> = {
  site: "issues.trackers.site",
  email: "issues.trackers.email",
};
const CONNECT_ERRORS: Record<string, MessageKey> = {
  rejected: "issues.trackers.rejected",
  duplicate: "issues.trackers.duplicate",
};

const keyName = (tracker: string) =>
  msg(tracker === "jira" ? "issues.trackers.key_token" : "issues.trackers.key_personal");
const sameAccount = (account: IssueTrackerAccount, bound: IssueTrackerFolder["bound"]) =>
  bound?.tracker === account.tracker && bound.accountId === account.accountId;
/** The account as the engine takes it. The first account of a tracker has no id. */
const idOf = ({ tracker, accountId }: IssueTrackerAccount) => ({
  tracker,
  ...(accountId !== null && { accountId }),
});

function summary(account: IssueTrackerAccount, folders: readonly IssueTrackerFolder[]): string {
  if (!account.connected) return msg("issues.trackers.not_connected");
  if (account.person === null) return msg("issues.trackers.refused");
  const count = folders.filter(({ bound }) => sameAccount(account, bound)).length;
  return count
    ? msg("issues.trackers.linked", { person: account.person, count })
    : msg("issues.trackers.none_linked", { person: account.person });
}

function KeyForm({
  account,
  add,
  onDone,
  onClose,
}: {
  account: IssueTrackerAccount;
  /** The key is of one more account. */
  add: boolean;
  onDone: () => Promise<void>;
  onClose: () => void;
}) {
  const id = React.useId();
  const [values, setValues] = React.useState<Record<string, string>>(() =>
    Object.fromEntries(account.fields.map(({ key, value }) => [key, add ? "" : value])),
  );
  const [key, setKey] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [notice, setNotice] = React.useState<string | null>(null);
  const ready = key.trim() && account.fields.every((field) => values[field.key]?.trim());

  const send = async () => {
    setBusy(true);
    setNotice(null);
    const fields = Object.fromEntries(
      account.fields.map((field) => [field.key, values[field.key]!.trim()]),
    );
    // The key leaves the page with the call, also when the tracker refuses it.
    setKey("");
    try {
      await engineCall("issueTrackers", "connect", {
        ...(add ? { tracker: account.tracker, add } : idOf(account)),
        key: key.trim(),
        ...(account.fields.length > 0 && { fields }),
      });
    } catch (error) {
      const reason = error instanceof EngineError ? error.reason : undefined;
      setNotice(msg(CONNECT_ERRORS[reason ?? ""] ?? "issues.trackers.connect_failed"));
      setBusy(false);
      return;
    }
    await onDone();
    onClose();
  };

  return (
    <form
      autoComplete="off"
      className="flex flex-col gap-2 rounded-lg border border-border/50 p-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (ready && !busy) void send();
      }}
    >
      {account.fields.map((field) => (
        <div key={field.key} className="flex flex-col gap-1">
          <Label htmlFor={`${id}-${field.key}`}>
            {FIELD_NAMES[field.key] ? msg(FIELD_NAMES[field.key]!) : field.key}
          </Label>
          <Input
            id={`${id}-${field.key}`}
            dir="ltr"
            spellCheck={false}
            maxLength={512}
            placeholder={field.example}
            value={values[field.key] ?? ""}
            onChange={(event) => setValues({ ...values, [field.key]: event.target.value })}
          />
        </div>
      ))}
      <div className="flex flex-col gap-1">
        <Label htmlFor={`${id}-key`}>{keyName(account.tracker)}</Label>
        <Input
          id={`${id}-key`}
          type="password"
          dir="ltr"
          autoFocus
          autoComplete="off"
          spellCheck={false}
          maxLength={4096}
          value={key}
          onChange={(event) => setKey(event.target.value)}
          aria-describedby={`${id}-hint`}
          className="font-mono"
        />
        <p id={`${id}-hint`} className="text-xs text-muted-foreground">
          {msg("issues.trackers.key_hint")}{" "}
          {account.keyUrl && (
            <a
              href={account.keyUrl}
              target="_blank"
              rel="noreferrer noopener"
              className="inline-flex items-center gap-0.5 rounded-sm font-medium text-primary underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-primary/45 focus-visible:outline-none"
            >
              {msg("issues.trackers.key_create")}
              <ArrowSquareOut aria-hidden className="size-3" />
            </a>
          )}
        </p>
      </div>
      {notice && (
        <p role="alert" className="text-xs text-destructive">
          {notice}
        </p>
      )}
      <div className="flex items-center justify-end gap-2">
        <Button type="button" variant="ghost" size="sm" onClick={onClose}>
          {msg("issues.cancel")}
        </Button>
        <Button type="submit" size="sm" disabled={busy || !ready} aria-busy={busy || undefined}>
          {busy && <Spinner name="issue-tracker-connect" idle={null} />}
          {msg("issues.trackers.connect")}
        </Button>
      </div>
    </form>
  );
}

/** Which teams or projects of the tracker each folder takes its issues from. */
function Folders({
  account,
  folders,
  onChanged,
}: {
  account: IssueTrackerAccount;
  folders: readonly IssueTrackerFolder[];
  onChanged: () => Promise<void>;
}) {
  /** What the user chose, until the engine gives it back. */
  const [picks, setPicks] = React.useState<Readonly<Record<string, readonly string[]>>>({});
  const queue = React.useRef<Promise<void>>(Promise.resolve());
  const waiting = React.useRef(0);

  const choose = (folder: string, scopes: readonly string[]) => {
    setPicks((last) => ({ ...last, [folder]: scopes }));
    waiting.current++;
    queue.current = queue.current.then(async () => {
      try {
        await engineCall("issueTrackers", "bind", { folder, ...idOf(account), scopes });
      } catch {
        toast.error(msg("issues.trackers.bind_failed"));
      }
      if (--waiting.current) return;
      await onChanged();
      if (!waiting.current) setPicks({});
    });
  };

  return (
    <div className="flex flex-col gap-1">
      <p className="text-xs text-muted-foreground">
        {msg(account.tracker === "jira" ? "issues.trackers.pick_projects" : "issues.trackers.pick_teams")}
      </p>
      <ul className="flex flex-col">
        {folders.map(({ id, path, bound }) => {
          const chosen = picks[id] ?? (sameAccount(account, bound) ? bound!.scopes : []);
          const name = (key: string) =>
            account.scopes.find((scope) => scope.key === key)?.name ?? key;
          const gone = chosen.filter((key) => !account.scopes.some((scope) => scope.key === key));
          const options = [...account.scopes.map(({ key }) => key), ...gone].filter(
            (key) => chosen.length < MOST_SCOPES || chosen.includes(key),
          );
          const folder = folderName(path);
          return (
            <li key={id} className="flex min-h-9 items-center justify-between gap-3">
              <bdi title={path} className="min-w-0 truncate text-sm">
                {folder}
              </bdi>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    aria-label={msg("issues.trackers.pick_aria", { tracker: account.name, folder })}
                    className="max-w-56 min-w-0 max-lg:min-h-11"
                  >
                    <bdi className="truncate">
                      {chosen.map(name).join(", ") || msg("issues.trackers.not_bound")}
                    </bdi>
                    <CaretDown aria-hidden className="size-3.5" />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="max-h-72 max-w-80 min-w-44">
                  {options.map((key) => {
                    const on = chosen.includes(key);
                    return (
                      <MenuChoice
                        key={key}
                        many
                        selected={on}
                        onSelect={() =>
                          choose(id, on ? chosen.filter((one) => one !== key) : [...chosen, key])
                        }
                      >
                        <bdi className="truncate">{name(key)}</bdi>
                        {name(key) !== key && (
                          <bdi className="text-xs text-muted-foreground">{key}</bdi>
                        )}
                      </MenuChoice>
                    );
                  })}
                </DropdownMenuContent>
              </DropdownMenu>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function Account({
  account,
  folders,
  canAdd,
  onChanged,
}: {
  account: IssueTrackerAccount;
  folders: readonly IssueTrackerFolder[];
  canAdd: boolean;
  onChanged: () => Promise<void>;
}) {
  const [form, setForm] = React.useState<"key" | "add" | null>(null);
  const [leaving, setLeaving] = React.useState(false);
  const usable = account.connected && account.person !== null;
  const binds =
    usable &&
    folders.length > 0 &&
    (account.scopes.length > 0 || folders.some(({ bound }) => sameAccount(account, bound)));

  const disconnect = async () => {
    setLeaving(true);
    try {
      await engineCall("issueTrackers", "disconnect", idOf(account));
      setForm(null);
      await onChanged();
    } catch {
      toast.error(msg("issues.trackers.disconnect_failed"));
    }
    setLeaving(false);
  };

  return (
    <li className="flex flex-col gap-2 px-3 py-2">
      <div className="flex items-center justify-between gap-3">
        <div className="flex min-w-0 flex-col">
          <bdi className="truncate text-sm">{account.name}</bdi>
          <span className="text-xs text-muted-foreground">{summary(account, folders)}</span>
        </div>
        <div className="flex shrink-0 items-center">
          {!account.connected ? (
            form === null && (
              <Button type="button" variant="ghost" size="sm" onClick={() => setForm("key")}>
                {msg("issues.trackers.connect")}
              </Button>
            )
          ) : (
            <>
              <IconAction
                label={msg("issues.trackers.replace_key", { tracker: account.name })}
                icon={PencilSimple}
                aria-pressed={form === "key"}
                onClick={() => setForm(form === "key" ? null : "key")}
              />
              <IconAction
                label={msg("issues.trackers.disconnect", { tracker: account.name })}
                icon={LinkBreak}
                disabled={leaving}
                onClick={() => void disconnect()}
              />
            </>
          )}
          {canAdd && (
            <IconAction
              label={msg("issues.trackers.add_account", { tracker: account.name })}
              icon={Plus}
              aria-pressed={form === "add"}
              onClick={() => setForm(form === "add" ? null : "add")}
            />
          )}
        </div>
      </div>
      {form && (
        <KeyForm
          key={form}
          account={account}
          add={form === "add"}
          onDone={onChanged}
          onClose={() => setForm(null)}
        />
      )}
      {binds && <Folders account={account} folders={folders} onChanged={onChanged} />}
    </li>
  );
}

/** Settings → Connectors on this Mac: the trackers that are not a Git host, and the folders that use them. */
export function IssueTrackersSection() {
  const { shown, data, failed, refreshing, reload } = useEngineRead(readTrackers);
  const wait = useFirstLoadWait(LIST_KEY, shown && !data && !failed, failed);
  if (!shown || data?.accounts.length === 0) return null;
  const changed = () => reload(true);
  return (
    <section data-setup="issue-trackers" className="mt-6 flex flex-col gap-2.5">
      <SettingsHeading icon={ListChecks}>{msg("issues.trackers.title")}</SettingsHeading>
      {failed && (
        <InlineErrorRow
          message={msg("issues.trackers.load_failed")}
          className="items-center py-2"
          action={
            <RetryIconButton
              label={msg("issues.retry")}
              onClick={() => void changed()}
              loading={refreshing}
            />
          }
        />
      )}
      {data ? (
        <PairedFields call="POST /local/engine/v1/issueTrackers/connect">
          <ul className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/50">
            {data.accounts.map((account) => (
              <Account
                key={`${account.tracker}:${account.accountId ?? ""}`}
                account={account}
                folders={data.folders}
                canAdd={
                  account.accountId === null &&
                  data.accounts.some((one) => one.tracker === account.tracker && one.connected)
                }
                onChanged={changed}
              />
            ))}
          </ul>
        </PairedFields>
      ) : (
        !failed && (
          <LoadingArea wait={wait}>
            <div className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/50">
              {["linear", "jira"].map((row) => (
                <div key={row} aria-hidden className="px-3 py-2">
                  <Skeleton width="30%" height={14} containerClassName="flex h-5 items-center" />
                  <Skeleton width="65%" height={12} containerClassName="flex h-4 items-center" />
                </div>
              ))}
            </div>
          </LoadingArea>
        )
      )}
    </section>
  );
}
