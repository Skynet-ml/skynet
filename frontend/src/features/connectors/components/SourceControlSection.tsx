"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type {
  AccountRule,
  HostAccounts,
  PullMergeMethod,
  SourceControlApi,
  SourceControlHost,
  SourceControlTool,
} from "@/features/local-engine/types";
import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { formatMsg, msg } from "@/shared/lib/messages";
import {
  GitBranch,
  GithubLogo,
  GitlabLogo,
  GitMerge,
  Key,
  Plus,
  Trash,
  UserCircle,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { InlineWarningRow } from "@/shared/ui/inline-warning-row";
import { LoadingArea } from "@/shared/ui/loading-area";
import { PrefSelect, PrefSwitch } from "@/shared/ui/pref-rows";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { Switch } from "@/shared/ui/primitives/switch";
import { IconAction } from "@/shared/ui/repo-item";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { Skeleton } from "@/shared/ui/skeleton";
import { PairedFields } from "@/shared/ui/paired-may";

import { HostLoginDialog } from "./HostLoginDialog";

const LIST_KEY = "settings:source-control";
const readServices = timedRead(LIST_KEY, () =>
  engineCall<Awaited<ReturnType<SourceControlApi["discover"]>>>("sourceControl", "discover"),
);
const readMethod = () =>
  engineCall<Awaited<ReturnType<SourceControlApi["mergeMethod"]>>>("sourceControl", "mergeMethod");

const METHODS: readonly PullMergeMethod[] = ["merge", "squash", "rebase", "fast-forward"];

function programState({ available, version }: SourceControlTool): string {
  if (!available) return msg("source_control.not_installed");
  return version
    ? formatMsg("source_control.installed", { version })
    : msg("source_control.installed_plain");
}

function accountState({ signedIn, accounts }: SourceControlHost): string {
  if (signedIn === null) return msg("source_control.unknown");
  if (!signedIn) return msg("source_control.not_signed_in");
  if (accounts.length === 0) return msg("source_control.signed_in");
  const names = accounts.map(({ account, host }) => (host ? `${account} (${host})` : account));
  return formatMsg("source_control.signed_in_as", { accounts: names.join(", ") });
}

/** A change of the settings. The list on screen is right again after `onSaved`, also after a refusal. */
async function save(
  method: "setOffered" | "setAccount" | "setHostOn",
  input: object,
  onSaved: () => Promise<unknown>,
) {
  try {
    await engineCall("sourceControl", method, input);
  } catch {
    toast.error(msg("settings.upkeep.save_failed"));
  }
  await onSaved();
}

function Service({
  tool,
  state,
  children,
}: {
  tool: SourceControlTool;
  state: string;
  children?: React.ReactNode;
}) {
  const Icon =
    tool.kind === "github" ? GithubLogo : tool.kind === "gitlab" ? GitlabLogo : GitBranch;
  return (
    <li className="flex items-center gap-3 px-3 py-2">
      <Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <div className="flex min-w-0 flex-1 flex-col">
        <bdi className="truncate text-sm">{tool.label}</bdi>
        <span className="text-xs break-words text-muted-foreground">{state}</span>
      </div>
      {children}
    </li>
  );
}

/** Off: the service does not show when a folder becomes a repository. */
function OfferedSwitch({ host, onSaved }: { host: SourceControlHost; onSaved: () => Promise<unknown> }) {
  const [picked, setPicked] = React.useState<boolean | null>(null);
  return (
    <Switch
      checked={picked ?? host.offered}
      disabled={picked !== null}
      aria-label={formatMsg("source_control.offer", { service: host.label })}
      onCheckedChange={(on) => {
        setPicked(on);
        void save("setOffered", { kind: host.kind, on }, onSaved).then(() => setPicked(null));
      }}
    />
  );
}

/** A saved account can be signed out now. It stays in the list, so the user sees the choice. */
const withSaved = (accounts: readonly string[], saved: string | null) =>
  saved === null || accounts.includes(saved) ? accounts : [saved, ...accounts];

/** The account of one owner or repository, in place of the account of the host. */
function RuleRow({
  rule,
  accounts,
  busy,
  onChange,
}: {
  rule: AccountRule;
  accounts: readonly string[];
  busy: boolean;
  onChange: (account: string | null) => void;
}) {
  const gone = !accounts.includes(rule.account);
  return (
    <div className="flex items-center gap-1">
      <div className="min-w-0 flex-1">
        <PrefSelect<string>
          icon={rule.kind === "owner" ? UserCircle : GitBranch}
          label={rule.name}
          description={
            gone
              ? formatMsg("source_control.rule_gone", { name: rule.name })
              : rule.kind === "owner"
                ? msg("source_control.rule_owner_more")
                : undefined
          }
          value={rule.account}
          options={withSaved(accounts, rule.account).map((value) => ({ value, label: value }))}
          onChange={onChange}
        />
      </div>
      <IconAction
        label={formatMsg("source_control.rule_remove", { name: rule.name })}
        icon={Trash}
        disabled={busy}
        onClick={() => onChange(null)}
      />
    </div>
  );
}

/** The owners and repositories that use another account than their host. */
function Rules({
  accounts,
  rules,
  busy,
  onChange,
}: {
  accounts: HostAccounts;
  rules: readonly AccountRule[];
  busy: boolean;
  onChange: (rule: Pick<AccountRule, "kind" | "name">, account: string | null) => void;
}) {
  const groups = [
    { kind: "owner", label: msg("source_control.rule_owners") },
    { kind: "repository", label: msg("source_control.rule_repositories") },
  ]
    .map((group) => ({
      ...group,
      rules: accounts.newRules.filter(({ kind }) => kind === group.kind),
    }))
    .filter((group) => group.rules.length > 0);
  return (
    <>
      <SettingsRow
        inline
        icon={GitBranch}
        label={formatMsg("source_control.rules", { host: accounts.host })}
        description={rules.length === 0 ? msg("source_control.rules_none") : undefined}
      >
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="outline" size="sm" disabled={busy || groups.length === 0}>
              <Plus aria-hidden="true" />
              {msg("source_control.rule_add")}
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            {groups.map((group) => (
              <React.Fragment key={group.kind}>
                <DropdownMenuLabel>{group.label}</DropdownMenuLabel>
                {group.rules.map((rule) => (
                  <DropdownMenuItem key={rule.name} onSelect={() => onChange(rule, rule.account)}>
                    <bdi>{rule.name}</bdi>
                  </DropdownMenuItem>
                ))}
              </React.Fragment>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      </SettingsRow>
      {rules.map((rule) => (
        <RuleRow
          key={`${rule.kind}:${rule.name}`}
          rule={rule}
          accounts={accounts.accounts}
          busy={busy}
          onChange={(account) => onChange(rule, account)}
        />
      ))}
    </>
  );
}

/** One host of a service: its use, and which signed-in account it takes. "auto" is the active one of its program. */
function AccountRows({
  kind,
  choice,
  onSaved,
}: {
  kind: string;
  choice: HostAccounts;
  onSaved: () => Promise<unknown>;
}) {
  // What the user picked, until the list on screen is right again.
  const [picked, setPicked] = React.useState<{ on?: boolean; account?: string } | null>(null);
  const { host, accounts, account, variable } = choice;
  const change = (method: "setAccount" | "setHostOn", input: object, next = {}) => {
    setPicked(next);
    void save(method, { kind, host, ...input }, onSaved).then(() => setPicked(null));
  };
  const on = picked?.on ?? choice.on;
  // The prefix keeps an account with the name "auto" apart.
  const saved = account === null ? "auto" : `as:${account}`;
  return (
    <>
      <PrefSwitch
        icon={GitBranch}
        label={formatMsg("source_control.use_host", { host })}
        description={formatMsg("source_control.use_host_more", { host })}
        checked={on}
        disabled={picked !== null}
        onChange={(next) => change("setHostOn", { on: next }, { on: next })}
      />
      {on && variable && (
        <InlineWarningRow message={formatMsg("source_control.account_variable", { variable })} />
      )}
      {on &&
        choice.broken.map((name) => (
          <InlineWarningRow
            key={name}
            message={formatMsg("source_control.account_broken", { account: name })}
          />
        ))}
      {on && (accounts.length > 1 || account !== null) && (
        <PrefSelect<string>
          icon={UserCircle}
          label={formatMsg("source_control.account", { host })}
          description={
            account !== null && !accounts.includes(account)
              ? msg("source_control.account_gone")
              : msg("source_control.account_more")
          }
          value={picked?.account ?? saved}
          options={[
            { value: "auto", label: msg("source_control.account_active") },
            ...withSaved(accounts, account).map((name) => ({ value: `as:${name}`, label: name })),
          ]}
          onChange={(next) =>
            change(
              "setAccount",
              { account: next === "auto" ? null : next.slice(3) },
              { account: next },
            )
          }
        />
      )}
      {on && choice.rules && (
        <Rules
          accounts={choice}
          rules={choice.rules}
          busy={picked !== null}
          onChange={({ kind: of, name }, next) =>
            change("setAccount", { account: next, rule: { kind: of, name } })
          }
        />
      )}
    </>
  );
}

/** The merge method that a pull request starts with. Null: the first one that its service allows. */
function MergeMethodRow() {
  const { shown, data, failed, refreshing, reload } = useEngineRead(readMethod);
  const [picked, setPicked] = React.useState<PullMergeMethod | "first" | null>(null);
  if (!shown) return null;
  if (failed && !data)
    return (
      <InlineErrorRow
        message={msg("source_control.load_failed")}
        className="items-center py-2"
        action={
          <RetryIconButton
            label={msg("source_control.check")}
            onClick={() => void reload()}
            loading={refreshing}
          />
        }
      />
    );
  const change = async (next: PullMergeMethod | "first") => {
    setPicked(next);
    try {
      await engineCall("sourceControl", "setMergeMethod", {
        method: next === "first" ? null : next,
      });
    } catch {
      toast.error(msg("settings.upkeep.save_failed"));
      setPicked(null);
    }
    await reload();
  };
  return (
    <PrefSelect<PullMergeMethod | "first">
      icon={GitMerge}
      label={msg("source_control.merge_method")}
      description={msg("source_control.merge_method_more")}
      value={picked ?? (data && (data.general ?? "first"))}
      options={[
        { value: "first", label: msg("source_control.merge_first") },
        ...METHODS.map((value) => ({ value, label: msg(`pull_requests.merge_${value}`) })),
      ]}
      onChange={(next) => void change(next)}
    />
  );
}

/** The Git services that this computer can use, and the accounts of their programs. Nothing without the engine. */
export function SourceControlSection() {
  const { shown, data, failed, refreshing, reload } = useEngineRead(readServices);
  const wait = useFirstLoadWait(LIST_KEY, shown && !data && !failed, failed);
  const [login, setLogin] = React.useState<string | null>(null);
  if (!shown) return null;
  const loginHost = data?.hosts.find(({ kind }) => kind === login);
  const check = (
    <RetryIconButton
      label={msg("source_control.check")}
      onClick={() => void reload(true)}
      loading={refreshing}
    />
  );
  return (
    <section data-setup="source-control" className="mt-6 flex flex-col gap-2.5">
      <div className="flex items-center justify-between gap-3">
        <SettingsHeading icon={GitBranch}>{msg("source_control.title")}</SettingsHeading>
        {data && !failed && check}
      </div>
      <p className="text-xs text-pretty text-muted-foreground">{msg("source_control.hint")}</p>
      {failed && (
        <InlineErrorRow
          message={msg("source_control.load_failed")}
          className="items-center py-2"
          action={check}
        />
      )}
      {data ? (
        <ul className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/50">
          {data.tools.map((tool) => (
            <Service key={`tool:${tool.kind}`} tool={tool} state={programState(tool)} />
          ))}
          {data.hosts.map((host) => (
            <Service
              key={`host:${host.kind}`}
              tool={host}
              state={
                host.available
                  ? [accountState(host), host.version && programState(host)]
                      .filter(Boolean)
                      .join(" · ")
                  : programState(host)
              }
            >
              {host.login && (
                <PairedFields
                  call={
                    host.login.app
                      ? "POST /local/engine/v1/sourceControl/startAppSignIn"
                      : "POST /local/engine/v1/sourceControl/saveLogin"
                  }
                >
                  <IconAction
                    label={formatMsg("host_login.title", { service: host.label })}
                    icon={Key}
                    onClick={() => setLogin(host.kind)}
                  />
                </PairedFields>
              )}
              <PairedFields call="POST /local/engine/v1/sourceControl/setOffered">
                <OfferedSwitch host={host} onSaved={() => reload()} />
              </PairedFields>
            </Service>
          ))}
        </ul>
      ) : (
        !failed && (
          <LoadingArea wait={wait}>
            <div className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/50">
              {["git", "github", "gitlab"].map((row) => (
                <div key={row} aria-hidden className="px-3 py-2">
                  <Skeleton width="30%" height={14} containerClassName="flex h-5 items-center" />
                  <Skeleton width="65%" height={12} containerClassName="flex h-4 items-center" />
                </div>
              ))}
            </div>
          </LoadingArea>
        )
      )}
      {data && (
        <p className="text-xs text-pretty text-muted-foreground">
          {msg("source_control.offer_more")}
        </p>
      )}
      {data?.hosts.flatMap((host) =>
        host.choices.map((choice) => (
          <PairedFields key={`${host.kind}:${choice.host}`} call="POST /local/engine/v1/sourceControl/setAccount">
            <AccountRows
              kind={host.kind}
              choice={choice}
              onSaved={() => reload()}
            />
          </PairedFields>
        )),
      )}
      <PairedFields call="POST /local/engine/v1/sourceControl/setMergeMethod">
        <MergeMethodRow />
      </PairedFields>
      {loginHost?.login && (
        <HostLoginDialog
          host={loginHost}
          login={loginHost.login}
          onClose={() => setLogin(null)}
          onSaved={() => reload()}
        />
      )}
    </section>
  );
}
