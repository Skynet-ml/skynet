"use client";

/* Settings → CLI providers on the Mac app: everything about one CLI, picked at the top. */

import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import * as React from "react";
import { useWait } from "@/shared/hooks/use-wait";
import { toast } from "react-toastify";
import {
  loadLoginFolders,
  loadUpdates,
  readSetups,
  readUpdates,
  subscribeSetups,
  subscribeUpdates,
  useCliUpdate,
} from "@/features/local-usage";
import { ManagedNote, ManagedSetting, useCliPolicy } from "@/features/managed-policy";
import { useSettingsModal } from "@/features/settings";
import type { CliSettings } from "@/shared/lib/api";
import { rememberLayout, useLayoutHint } from "@/shared/lib/layout-hint";
import { formatMsg, msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";
import { Disclosure } from "@/shared/ui/disclosure";
import { Trash } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { LoadingArea } from "@/shared/ui/loading-area";
import { Button } from "@/shared/ui/primitives/button";
import { PairedMay } from "@/shared/ui/paired-may";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone, IconButtonBone, TextBone } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { useCliSettings } from "../hooks/use-cli-settings";
import { providersLoading, useHostCliProviders } from "../hooks/use-host-cli-providers";
import {
  PROVIDERS_CHANGED_EVENT,
  PROVIDER_STATE_LABELS,
  groupProviders,
  providerName,
  providerState,
  type HostCliProvider,
} from "../lib/add-provider";
import { CliAccountsSection, CliAccountsSkeleton } from "./CliAccounts";
import { CliModelSettings } from "./CliModelSettings";
import { CliPicker, type CliPickerOption } from "./CliPicker";
import {
  FieldRow,
  FieldRowSkeleton,
  type FieldShape,
  fieldShape,
  SettingsLoadError,
  SharedRows,
  SignInTerminalSkeleton,
} from "./CliSettingsFields";
import { CursorAccount } from "./CursorAccount";
import { OwnAgentForm } from "./OwnAgentForm";
import {
  AddProviderDialog,
  announceChange,
  DocsLink,
  Mark,
  ProviderSignIn,
  TERMINAL_CLIS,
} from "./ProviderSetup";

type Setups = ReturnType<typeof readSetups>;
type ProviderList = ReturnType<typeof useHostCliProviders>;

/** The rarely used fields, which show under Advanced with the program path and the variables. */
const ADVANCED = new Set(["configFolder", "launchFlags"]);

const fieldsKey = (id: string) => `cli-settings-fields:${id}`;
// The fields of a CLI that this device did not show before.
const FIRST_FIELDS: Record<string, FieldShape[]> = {
  "claude-code": [
    { key: "autoSwitchAccount", kind: "toggle" },
    { key: "chrome", kind: "toggle" },
    { key: "autoCompactTokens", kind: "number" },
    { key: "extraFolders", kind: "paths" },
  ],
  "codex-cli": [{ key: "autoSwitchAccount", kind: "toggle" }],
  pi: [{ key: "autoSwitchAccount", kind: "toggle" }],
  fx: [{ key: "autoSwitchAccount", kind: "toggle" }],
  antigravity: [{ key: "autoSwitchAccount", kind: "toggle" }],
  "acp:factory-droid": [{ key: "autoSwitchAccount", kind: "toggle" }],
  opencode: [
    { key: "autoSwitchAccount", kind: "toggle" },
    { key: "serverUrl", kind: "text" },
    { key: "serverPassword", kind: "secret" },
  ],
};

/** The bones of `CliSettingsRows`, with the fields that the CLI last had. */
function CliSettingsRowsSkeleton({ id }: { id: string }) {
  const fields = useLayoutHint<FieldShape[]>(fieldsKey(id)) ?? FIRST_FIELDS[id] ?? [];
  return (
    <div className="flex flex-col gap-4">
      {fields.length > 0 && (
        <div className="flex flex-col">
          {fields.map((shape) => (
            <FieldRowSkeleton key={shape.key} shape={shape} />
          ))}
        </div>
      )}
      <div className="flex min-h-[44px] items-center gap-2 text-sm font-medium lg:min-h-[24px] any-pointer-coarse:min-h-[44px]">
        <Bone className="size-4 rounded-sm" />
        <TextBone>{msg("cli_settings.advanced")}</TextBone>
      </div>
    </div>
  );
}

const signedOutKey = (id: string) => `cli-signed-out:${id}`;

/** The bones of the whole page of one CLI: the picker, its actions and its settings. */
function CliPageSkeleton({ id }: { id: string }) {
  const wasSignedOut = useLayoutHint<boolean>(signedOutKey(id)) === true;
  return (
    <SkeletonStatus>
      <div className="flex flex-col gap-4">
        <div className="flex flex-col gap-2">
          <Bone className={cn(TOUCH_FIELD_SM, "w-full rounded-xl")} />
          <div className="flex min-h-8 items-center gap-1">
            <span className="text-xs">
              <TextBone>{msg("localUsage.cliVersion")} 1.0.0</TextBone>
            </span>
            <div className="ms-auto flex shrink-0 items-center gap-1">
              {/* The docs link. */}
              <IconButtonBone />
            </div>
          </div>
        </div>
        {wasSignedOut && id !== "antigravity" && <SignInTerminalSkeleton />}
        <CliAccountsSkeleton id={id} />
        <CliSettingsRowsSkeleton id={id} />
      </div>
    </SkeletonStatus>
  );
}

// The picked CLI outlives the tab, so a visit to another tab keeps it.
let lastPicked: string | null = null;

/** What stops the CLI from use, for its item in the dropdown. */
function cliState(provider: HostCliProvider, setups: Setups): CliPickerOption["state"] {
  const state = providerState(provider);
  if (state !== "ready") return { tone: "cancelled", text: msg(PROVIDER_STATE_LABELS[state]) };
  const cli = TERMINAL_CLIS[provider.id];
  return cli && setups[cli].folder === "signed_out"
    ? { tone: "paused", text: msg("local_providers.wizard.step.sign_in") }
    : undefined;
}

export function CliSettingsTab() {
  return usePairedBrowser() ? <PairedCliSettings /> : <OwnerCliSettings />;
}

/**
 * What a paired browser may change of the CLIs, as in T3: the accounts in the engine, the models and the settings.
 * The sign-in, the install and the removal of a CLI are for the owner's window.
 */
function PairedCliSettings() {
  const { targetFocus, clearFocus } = useSettingsModal();
  const [picked, setPicked] = React.useState(targetFocus);
  React.useEffect(() => {
    if (!targetFocus) return;
    setPicked(targetFocus);
    clearFocus();
  }, [targetFocus, clearFocus]);
  const { providers, error, reload } = useHostCliProviders();
  React.useEffect(() => {
    window.addEventListener(PROVIDERS_CHANGED_EVENT, reload);
    return () => window.removeEventListener(PROVIDERS_CHANGED_EVENT, reload);
  }, [reload]);
  const rows = React.useMemo(() => {
    if (!providers) return null;
    const { firstClass, found, available } = groupProviders(providers);
    return [...firstClass, ...found, ...available];
  }, [providers]);
  const provider =
    rows?.find((row) => row.id === picked) ??
    rows?.find((row) => providerState(row) === "ready") ??
    rows?.[0];
  const wait = useWait({ key: "cli-settings-list", active: !error && !rows, failed: error });
  return (
    <div className="flex flex-col gap-4">
      {error && !rows && (
        <InlineErrorRow
          message={msg("local_providers.load_failed")}
          action={
            <Button variant="ghost" size="xs" onClick={reload}>
              {msg("local_providers.retry")}
            </Button>
          }
        />
      )}
      {!error && !rows && (
        <SkeletonStatus>
          <CliAccountsSkeleton id={picked ?? "claude-code"} wait={wait} />
        </SkeletonStatus>
      )}
      {rows && provider && (
        <>
          <CliPicker
            value={provider.id}
            options={rows.map((row) => {
              const state = providerState(row);
              return {
                id: row.id,
                name: providerName(row),
                logo: <Mark provider={row} size={20} />,
                state:
                  state === "ready"
                    ? undefined
                    : { tone: "cancelled", text: msg(PROVIDER_STATE_LABELS[state]) },
              };
            })}
            onChange={setPicked}
          />
          <CliAccountsSection key={provider.id} providerId={provider.id} />
          {/* The default model needs less than the list around it, which has its own gate. */}
          <PairedMay call="POST /local/engine/v1/models/setDefault">
            {providerState(provider) !== "install" && <CliModelSettings key={provider.id} provider={provider} />}
          </PairedMay>
          <PairedMay call="PUT /local/host-cli/providers/claude-code/settings">
            <CliSettingsRows key={provider.id} provider={provider} />
          </PairedMay>
        </>
      )}
      <CursorAccount />
    </div>
  );
}

function OwnerCliSettings() {
  const { targetFocus, clearFocus } = useSettingsModal();
  const [picked, setPicked] = React.useState(targetFocus ?? lastPicked);
  React.useEffect(() => {
    if (!targetFocus) return;
    setPicked(targetFocus);
    clearFocus();
  }, [targetFocus, clearFocus]);
  const list = useHostCliProviders();
  const { providers, error, reload } = list;
  const setups = React.useSyncExternalStore(subscribeSetups, readSetups, readSetups);
  // Every agent that the user can add is an agent of the public list or the user's own.
  const agentPolicy = useCliPolicy("acp:");
  const mayAdd = !agentPolicy.refused && !agentPolicy.locked;
  const [adding, setAdding] = React.useState(false);
  // The agent that the Add dialog added, until the list with it loads.
  const [added, setAdded] = React.useState<string | null>(null);
  React.useEffect(() => {
    void loadLoginFolders();
    void loadUpdates();
    window.addEventListener(PROVIDERS_CHANGED_EVENT, reload);
    return () => window.removeEventListener(PROVIDERS_CHANGED_EVENT, reload);
  }, [reload]);
  const rows = React.useMemo(() => {
    if (!providers) return null;
    const { firstClass, found, available } = groupProviders(providers);
    return [...firstClass, ...found, ...available];
  }, [providers]);
  React.useEffect(() => {
    if (!added || !rows?.some((row) => row.id === added)) return;
    setAdded(null);
    setPicked(added);
  }, [rows, added]);
  // The first CLI that is signed in, or whose check still runs. A CLI that installs or signs in
  // gets no check, so it does not hold the page.
  const first = rows?.find((row) => {
    const cli = TERMINAL_CLIS[row.id];
    if (!cli) return false;
    const { folder, step } = setups[cli];
    return folder === "signed_in" || (folder === null && step === "idle");
  });
  const firstCli = first && TERMINAL_CLIS[first.id];
  // The first signed-in CLI is only the start: a sign-in or sign-out must not change what shows.
  const start = firstCli && setups[firstCli].folder === null ? undefined : (first ?? rows?.[0]);
  React.useEffect(() => {
    if (!picked && start) setPicked(start.id);
    if (picked) lastPicked = picked;
  }, [picked, start]);
  const provider = rows?.find((row) => row.id === picked) ?? start;
  const loading = !error && !(rows && provider);
  // Reads that began before this wait would teach it a time that is too short.
  // A picked CLI does not wait for the sign-in checks, which another view can start too.
  const [joined] = React.useState(
    () =>
      providersLoading() ||
      (!picked && Object.values(setups).some((setup) => setup.startedAt !== null)),
  );
  const wait = useWait({
    // A picked CLI waits only for the list; without one the page also waits for the sign-in checks.
    key: picked ? "cli-settings-list" : "cli-settings-page",
    active: loading,
    failed: error || joined,
  });

  return (
    <div className="flex flex-col gap-4" data-setup="cli-subscriptions">
      {error && !rows && (
        <InlineErrorRow
          message={msg("local_providers.load_failed")}
          action={
            <Button variant="ghost" size="xs" onClick={reload}>
              {msg("local_providers.retry")}
            </Button>
          }
        />
      )}
      {loading && (
        <div className="relative">
          <CliPageSkeleton id={picked ?? "claude-code"} />
          <WaitProgress floating wait={wait} label={msg("localUsage.setup.status.checking")} />
        </div>
      )}
      {rows && provider && (
        <CliDetails
          key={provider.id}
          provider={provider}
          setups={setups}
          list={list}
          onRemoved={() => setPicked((now) => (now === provider.id ? null : now))}
          picker={
            <CliPicker
              value={provider.id}
              options={rows.map((row) => ({
                id: row.id,
                name: providerName(row),
                logo: <Mark provider={row} size={20} />,
                state: cliState(row, setups),
              }))}
              onChange={setPicked}
              onAdd={mayAdd ? () => setAdding(true) : undefined}
            />
          }
        />
      )}
      {rows && mayAdd && <OwnAgentForm addOwn={list.addOwn} onAdded={setAdded} />}
      <CursorAccount />
      <AddProviderDialog open={adding} onOpenChange={setAdding} onAdded={setAdded} />
    </div>
  );
}

/** An icon action whose tooltip and accessible name say what it does. */
function IconAction({
  icon: Icon,
  label,
  disabled,
  onClick,
}: {
  icon: typeof Trash;
  label: string;
  disabled?: boolean;
  onClick: () => void;
}) {
  return (
    <TooltipButton tooltip={label} side="top">
      <Button
        variant="ghost"
        size="icon-sm"
        className="text-muted-foreground hover:text-foreground"
        aria-label={label}
        disabled={disabled}
        onClick={onClick}
      >
        <Icon className="size-4 group-hover/btn:scale-110" aria-hidden />
      </Button>
    </TooltipButton>
  );
}

function CliDetails({
  provider,
  setups,
  list,
  picker,
  onRemoved,
}: {
  provider: HostCliProvider;
  setups: Setups;
  list: ProviderList;
  picker: React.ReactNode;
  onRemoved: () => void;
}) {
  const name = providerName(provider);
  const cli = TERMINAL_CLIS[provider.id] ?? null;
  // An install goes on into its sign-in, so its terminal stays until that ends.
  const [connecting, setConnecting] = React.useState(false);
  const missing = connecting || providerState(provider) === "install";
  const signedIn = cli !== null && setups[cli].folder === "signed_in";
  const [busy, setBusy] = React.useState(false);
  const { refused, locked } = useCliPolicy(provider.id);
  const row = React.useRef<HTMLDivElement>(null);
  const update = useCliUpdate(provider.id, name, row);
  const updates = React.useSyncExternalStore(subscribeUpdates, readUpdates, readUpdates);
  const version = updates.updates.find((each) => each.id === provider.id)?.current;

  const change = async (request: () => Promise<void>) => {
    setBusy(true);
    try {
      await request();
      announceChange();
    } catch (error) {
      toast.error(userErrorMessage(error, msg("local_providers.wizard.save_failed")));
    } finally {
      setBusy(false);
    }
  };

  // A sign-in or an install that runs shows its own state, also while the check of the CLI runs again.
  const unchecked =
    cli !== null && !missing && setups[cli].step === "idle" ? setups[cli].folder : undefined;
  const wasSignedOut = useLayoutHint<boolean>(signedOutKey(provider.id)) === true;
  const folder = cli && setups[cli].folder;
  React.useEffect(() => {
    if (folder === "signed_in" || folder === "signed_out")
      rememberLayout(signedOutKey(provider.id), folder === "signed_out");
  }, [folder, provider.id]);
  const checkWait = useWait({
    key: "cli-sign-in-check",
    active: unchecked === null,
    subject: provider.id,
    startedAt: cli && setups[cli].startedAt,
    failed: folder !== "signed_in" && folder !== "signed_out",
  });
  let signIn: React.ReactNode = null;
  if (cli && unchecked === null) {
    // Signed out shows the sign-in terminal; Antigravity shows it in its account row.
    signIn = provider.id !== "antigravity" && wasSignedOut && (
      <LoadingArea wait={checkWait}>
        <SkeletonStatus>
          <SignInTerminalSkeleton />
        </SkeletonStatus>
      </LoadingArea>
    );
  } else if (cli && unchecked === "error") {
    signIn = (
      <InlineErrorRow
        message={msg("localUsage.setup.error.check", { cli: name })}
        action={
          <Button variant="ghost" size="xs" onClick={() => void loadLoginFolders(true, [cli])}>
            {msg("local_providers.retry")}
          </Button>
        }
      />
    );
  } else if (missing || (cli && cli !== "antigravity" && !signedIn)) {
    // Every other sign-in is in the account row, so two sign-in panels never show at once.
    signIn = (
      <ProviderSignIn
        id={provider.id}
        onInstalled={() => setConnecting(true)}
        onReady={() => setConnecting(false)}
      />
    );
  }

  return (
    <>
      <div className="flex flex-col gap-2">
        <div ref={row}>{picker}</div>
        <div className="flex min-h-8 items-center gap-1">
          {version && (
            <span className="min-w-0 truncate text-xs text-muted-foreground">
              {msg("localUsage.cliVersion")} <bdi className="tabular-nums">{version}</bdi>
            </span>
          )}
          <div className="ms-auto flex shrink-0 items-center gap-1">
            {provider.install_url && <DocsLink href={provider.install_url} name={name} />}
            {update.button}
            {provider.kind === "acp" && !locked && (
              <IconAction
                icon={Trash}
                label={msg("local_providers.remove_named", { name })}
                disabled={busy}
                onClick={() =>
                  void change(async () => {
                    await list.remove(provider.id);
                    onRemoved();
                  })
                }
              />
            )}
          </div>
        </div>
        {update.note}
      </div>
      {refused && (
        <ManagedNote
          policy={refused}
          text={formatMsg("managed_policy.cli_refused", { organization: refused.organization, cli: name })}
        />
      )}
      {signIn && !refused && (
        <div className="animate-in fade-in duration-150 motion-reduce:animate-none">{signIn}</div>
      )}
      <CliAccountsSection providerId={provider.id} />
      {!missing && <CliModelSettings provider={provider} />}
      <CliSettingsRows provider={provider} />
    </>
  );
}

/** The CLI's own settings, with the rarely used ones under Advanced. */
function CliSettingsRows({ provider }: { provider: HostCliProvider }) {
  const id = React.useId();
  const { settings, failed, reload, save } = useCliSettings(provider.id);
  const [open, setOpen] = React.useState(false);
  const { locked, field: fieldPolicy } = useCliPolicy(provider.id);
  const row = (field: CliSettings["fields"][number]) => (
    <ManagedSetting key={field.key} policy={locked ? null : fieldPolicy(field.key)}>
      <FieldRow field={field} save={save} />
    </ManagedSetting>
  );
  const wait = useWait({
    key: "cli-settings",
    active: !settings && !failed,
    subject: provider.id,
    failed,
  });
  // The terminal is the only sign-in, so the saved sign-in values have no fields here.
  const fields = settings?.fields.filter((field) => field.group === "settings") ?? [];
  const main = fields.filter((field) => !ADVANCED.has(field.key));
  React.useEffect(() => {
    if (!settings) return;
    const shown = settings.fields.filter(
      (field) => field.group === "settings" && !ADVANCED.has(field.key),
    );
    rememberLayout(fieldsKey(provider.id), shown.map(fieldShape));
  }, [settings, provider.id]);
  return (
    <>
      {main.length > 0 && (
        <ManagedSetting policy={locked}>
          <div className="flex flex-col">{main.map(row)}</div>
        </ManagedSetting>
      )}
      {failed && !settings && <SettingsLoadError onRetry={reload} />}
      {!failed && !settings && (
        <LoadingArea wait={wait}>
          <SkeletonStatus>
            <CliSettingsRowsSkeleton id={provider.id} />
          </SkeletonStatus>
        </LoadingArea>
      )}
      {settings && (
        // Wider by the focus ring, which the closed state's clipping would cut; the rows still line up.
        <div className="-mx-1 [&>div>button]:mx-1">
          <Disclosure
            id={id}
            label={msg("cli_settings.advanced")}
            open={open}
            onOpenChange={setOpen}
          >
            <ManagedSetting policy={locked}>
              <div className="flex flex-col px-1 pb-1">
                <SharedRows
                  settings={settings}
                  save={save}
                  programPolicy={locked ? null : fieldPolicy("program")}
                  envPolicy={locked ? null : fieldPolicy("env")}
                />
                {fields.filter((field) => ADVANCED.has(field.key)).map(row)}
              </div>
            </ManagedSetting>
          </Disclosure>
        </div>
      )}
    </>
  );
}
