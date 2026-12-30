"use client";

import * as React from "react";

import {
  archiveChatEnvironment,
  listChatEnvironments,
  runChatEnvironmentSetup,
  saveChatEnvironment,
  type ChatEnvironment,
  type ChatEnvironmentBody,
  type ChatRepositoryConfig,
} from "@/shared/lib/api";
import { useWait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog, guardOpenChange } from "@/shared/ui/confirm-dialog";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Switch } from "@/shared/ui/primitives/switch";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { Segmented } from "@/shared/ui/segmented";
import { SETTINGS_DESCRIPTION_CLASS, SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { BusyLabel, Spinner } from "@/shared/ui/spinner";
import { WaitProgress } from "@/shared/ui/wait-progress";

const SETUP_POLL_MS = 3_000;
const CODE_CLASS = "resize-y font-mono text-xs";

const SETUP_TEXT = {
  running: "agent.workspace.environment.setup_running",
  done: "agent.workspace.environment.setup_done",
  failed: "agent.workspace.environment.setup_failed",
  stopped: "agent.workspace.environment.setup_stopped",
} as const;

const LEVEL_TEXT = {
  none: ["agent.workspace.environment.network_none", "agent.workspace.environment.network_none_hint"],
  limited: [
    "agent.workspace.environment.network_limited",
    "agent.workspace.environment.network_limited_hint",
  ],
  full: ["agent.workspace.environment.network_full", "agent.workspace.environment.network_full_hint"],
} as const;
const LEVELS = ["none", "limited", "full"] as const;
/** What the form of a new environment shows; the server has the same default. */
const DEFAULT_LEVEL: ChatEnvironmentBody["network_level"] = "limited";

/** The server's defaults: files that the agent reads are on, code from the repository is off. */
const DEFAULT_REPOSITORY_CONFIG: ChatRepositoryConfig = {
  instructions: true,
  skills: true,
  hooks: false,
  mcp_servers: false,
};

const REPOSITORY_SWITCHES = [
  {
    key: "instructions",
    label: "agent.workspace.environment.repository.instructions",
    hint: "agent.workspace.environment.repository.instructions_hint",
  },
  {
    key: "skills",
    label: "agent.workspace.environment.repository.skills",
    hint: "agent.workspace.environment.repository.skills_hint",
  },
  {
    key: "hooks",
    label: "agent.workspace.environment.repository.hooks",
    hint: "agent.workspace.environment.repository.hooks_hint",
  },
  {
    key: "mcp_servers",
    label: "agent.workspace.environment.repository.mcp_servers",
    hint: "agent.workspace.environment.repository.mcp_servers_hint",
  },
] as const;

/** The form's fields; the hosts are one on each line. */
interface Draft {
  level: ChatEnvironmentBody["network_level"];
  packages: boolean;
  name: string;
  hosts: string;
  script: string;
  variables: string;
  image: string;
  dockerfile: string;
}

type TextField = Exclude<keyof Draft, "level" | "packages">;

function draftOf(environment: ChatEnvironment | null): Draft {
  return {
    level: environment?.network_level ?? DEFAULT_LEVEL,
    packages: environment?.allow_package_managers ?? true,
    name: environment?.name ?? "",
    hosts: environment?.allowed_hosts.join("\n") ?? "",
    script: environment?.setup_script ?? "",
    variables: environment?.variables ?? "",
    image: environment?.image ?? "",
    dockerfile: environment?.dockerfile ?? "",
  };
}

function bodyOf(draft: Draft, repositoryConfig: ChatRepositoryConfig): ChatEnvironmentBody {
  return {
    name: draft.name.trim(),
    setup_script: draft.script,
    variables: draft.variables,
    network_level: draft.level,
    allow_package_managers: draft.packages,
    allowed_hosts: draft.hosts.split(/[\s,]+/).filter(Boolean),
    image: draft.image.trim() || null,
    dockerfile: draft.dockerfile.trim() ? draft.dockerfile : null,
    repository_config: repositoryConfig,
  };
}

const errorText = (error: unknown) => (error instanceof Error ? error.message : String(error));

interface ChatEnvironmentDialogProps {
  /** The environment to change; null for a new one. */
  environment: ChatEnvironment | null;
  onClose: () => void;
  /** Called with each saved state, so the caller's list and choice stay right. */
  onSaved: (environment: ChatEnvironment) => void;
  onArchived: (id: string) => void;
}

/** The settings of one web chat environment, with a run of only its setup script. */
export function ChatEnvironmentDialog({
  environment,
  onClose,
  onSaved,
  onArchived,
}: ChatEnvironmentDialogProps) {
  const [saved, setSaved] = React.useState(environment);
  const [draft, setDraft] = React.useState(() => draftOf(environment));
  const [repositoryConfig, setRepositoryConfig] = React.useState(
    environment?.repository_config ?? DEFAULT_REPOSITORY_CONFIG,
  );
  const [busy, setBusy] = React.useState<"save" | "setup" | "archive" | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [archiving, setArchiving] = React.useState(false);
  const fieldId = React.useId();

  const savedId = saved?.id ?? null;
  const running = saved?.setup?.state === "running";
  // The dialog can open in the middle of a setup, and then it does not see the whole time.
  const [joined] = React.useState(running);
  const setupWait = useWait({
    key: "environment-setup",
    active: running,
    subject: savedId,
    failed: joined || saved?.setup?.state !== "done",
  });
  React.useEffect(() => {
    if (!running || !savedId) return;
    const abort = new AbortController();
    const timer = setInterval(() => {
      // A failed read says nothing about the setup, so the next one asks again.
      void listChatEnvironments(abort.signal)
        .then((list) => {
          const now = list.find((item) => item.id === savedId);
          if (now && !abort.signal.aborted) setSaved(now);
        })
        .catch(() => {});
    }, SETUP_POLL_MS);
    return () => {
      clearInterval(timer);
      abort.abort();
    };
  }, [running, savedId]);

  const act = async (kind: "save" | "setup" | "archive", action: () => Promise<void>) => {
    setBusy(kind);
    setError(null);
    try {
      await action();
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setBusy(null);
    }
  };
  const store = async () => {
    const next = await saveChatEnvironment(savedId, bodyOf(draft, repositoryConfig));
    setSaved(next);
    onSaved(next);
    return next;
  };
  const save = () =>
    act("save", async () => {
      await store();
      onClose();
    });
  const runSetup = () =>
    act("setup", async () => {
      const { id } = await store();
      setSaved(await runChatEnvironmentSetup(id));
    });
  const archive = () =>
    act("archive", async () => {
      if (!savedId) return;
      try {
        await archiveChatEnvironment(savedId);
      } finally {
        setArchiving(false);
      }
      onArchived(savedId);
      onClose();
    });

  const field = (key: TextField) => ({
    id: `${fieldId}-${key}`,
    value: draft[key],
    onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
      setDraft((now) => ({ ...now, [key]: event.target.value })),
  });
  const label = (key: keyof Draft, text: string) => (
    <Label htmlFor={`${fieldId}-${key}`}>{text}</Label>
  );
  const hint = (key: keyof Draft, text: string) => (
    <p id={`${fieldId}-${key}-hint`} className="text-xs text-muted-foreground">
      {text}
    </p>
  );
  const bothImages = Boolean(draft.image.trim() && draft.dockerfile.trim());
  const blocked = busy !== null || !draft.name.trim() || bothImages;
  const setup = saved?.setup ?? null;
  const setupLog = [setup?.output, setup?.state === "running" ? null : setup?.reason]
    .filter(Boolean)
    .join("\n");

  return (
    <>
      <Dialog open onOpenChange={guardOpenChange(busy !== null, (open) => !open && onClose())}>
        <DialogContent className="max-h-[90dvh] w-[min(40rem,92vw)] max-w-[min(40rem,92vw)] overflow-y-auto sm:max-w-2xl">
          <DialogTitleRow
            title={msg(
              saved
                ? "agent.workspace.environment.title_edit"
                : "agent.workspace.environment.title_new",
            )}
            description={msg("agent.workspace.environment.description")}
          />
          <div className="flex min-w-0 flex-col gap-4">
            <div className="flex flex-col gap-1.5">
              {label("name", msg("datasets.rename.label"))}
              <Input dir="auto" maxLength={100} {...field("name")} />
            </div>
            <div className="flex flex-col gap-1.5">
              <span className="text-sm font-medium">
                {msg("agent.workspace.environment.network")}
              </span>
              <Segmented
                label={msg("agent.workspace.environment.network")}
                value={draft.level}
                onChange={(level) => setDraft((now) => ({ ...now, level }))}
                options={LEVELS.map((value) => ({ value, label: msg(LEVEL_TEXT[value][0]) }))}
              />
              {hint("level", msg(LEVEL_TEXT[draft.level][1]))}
              {saved && (
                <p className="text-xs text-muted-foreground">
                  {msg("agent.workspace.environment.network_restart_hint")}
                </p>
              )}
            </div>
            {draft.level === "limited" && (
              <>
                <div className="flex flex-col gap-1.5">
                  {label("hosts", msg("agent.workspace.environment.hosts"))}
                  <Textarea
                    dir="ltr"
                    rows={3}
                    spellCheck={false}
                    className={CODE_CLASS}
                    aria-describedby={`${fieldId}-hosts-hint`}
                    {...field("hosts")}
                  />
                  {hint("hosts", msg("agent.workspace.environment.hosts_hint"))}
                </div>
                <div className="flex items-center justify-between gap-3">
                  <div className="flex min-w-0 flex-col gap-1">
                    {label("packages", msg("agent.workspace.environment.packages"))}
                    {hint("packages", msg("agent.workspace.environment.packages_hint"))}
                  </div>
                  <Switch
                    id={`${fieldId}-packages`}
                    aria-describedby={`${fieldId}-packages-hint`}
                    checked={draft.packages}
                    onCheckedChange={(packages) => setDraft((now) => ({ ...now, packages }))}
                  />
                </div>
              </>
            )}
            <div className="flex flex-col gap-1.5">
              {label("variables", msg("agent.workspace.environment.variables"))}
              <Textarea
                dir="ltr"
                rows={3}
                spellCheck={false}
                autoComplete="off"
                className={CODE_CLASS}
                aria-describedby={`${fieldId}-variables-hint`}
                {...field("variables")}
              />
              {hint("variables", msg("agent.workspace.environment.variables_hint"))}
            </div>
            <div className="flex flex-col gap-1.5">
              {label("image", msg("agent.workspace.environment.image"))}
              <Input
                dir="ltr"
                maxLength={512}
                spellCheck={false}
                className="font-mono text-xs"
                aria-describedby={`${fieldId}-image-hint`}
                aria-invalid={bothImages || undefined}
                {...field("image")}
              />
              {label("dockerfile", "Dockerfile")}
              <Textarea
                dir="ltr"
                rows={3}
                spellCheck={false}
                className={CODE_CLASS}
                aria-describedby={`${fieldId}-image-hint`}
                aria-invalid={bothImages || undefined}
                {...field("dockerfile")}
              />
              <p
                id={`${fieldId}-image-hint`}
                className={cn("text-xs text-muted-foreground", bothImages && "text-destructive")}
              >
                {msg("agent.workspace.environment.image_hint")}
              </p>
            </div>
            <div className="flex flex-col gap-1.5">
              {label("script", msg("agent.workspace.environment.script"))}
              <Textarea
                dir="ltr"
                rows={6}
                spellCheck={false}
                className={CODE_CLASS}
                aria-describedby={`${fieldId}-script-hint`}
                {...field("script")}
              />
              {hint("script", msg("agent.workspace.environment.script_hint"))}
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={blocked || running || !draft.script.trim()}
                  onClick={() => void runSetup()}
                >
                  <BusyLabel busy={busy === "setup"} name="environment-setup-start">
                    {msg("agent.workspace.environment.run_setup")}
                  </BusyLabel>
                </Button>
                <span className="min-w-0 flex-1 text-xs text-muted-foreground">
                  {msg("agent.workspace.environment.run_setup_hint")}
                </span>
              </div>
              {setup && (
                <div data-setup-state={setup.state} className="flex min-w-0 flex-col gap-1.5">
                  <p
                    role="status"
                    className={cn(
                      "flex items-center gap-2 text-sm",
                      setup.state === "failed" && "text-destructive",
                    )}
                  >
                    {running && <Spinner now className="size-3.5" />}
                    {msg(SETUP_TEXT[setup.state])}
                  </p>
                  <WaitProgress
                    wait={setupWait}
                    label={msg("agent.workspace.environment.run_setup")}
                  />
                  {/* The place of the log, until it or the progress shows. */}
                  {running && !setupWait && !setupLog && <Bone className="h-14 w-full" />}
                  {setupLog && (
                    <pre
                      dir="ltr"
                      tabIndex={0}
                      className="max-h-56 overflow-auto whitespace-pre-wrap rounded-md border border-border/40 bg-muted/40 p-2 font-mono text-xs wrap-anywhere"
                    >
                      {setupLog}
                    </pre>
                  )}
                </div>
              )}
            </div>
            <div
              role="group"
              aria-labelledby={`${fieldId}-repository`}
              aria-describedby={`${fieldId}-repository-hint`}
              className="flex flex-col gap-1.5"
            >
              <SettingsHeading id={`${fieldId}-repository`}>
                {msg("agent.workspace.environment.repository.heading")}
              </SettingsHeading>
              <p id={`${fieldId}-repository-hint`} className={SETTINGS_DESCRIPTION_CLASS}>
                {msg("agent.workspace.environment.repository.hint")}
              </p>
              <div>
                {REPOSITORY_SWITCHES.map((item) => (
                  <SettingsRow
                    inline
                    key={item.key}
                    label={msg(item.label)}
                    description={<span id={`${fieldId}-${item.key}-hint`}>{msg(item.hint)}</span>}
                  >
                    <Switch
                      checked={repositoryConfig[item.key]}
                      onCheckedChange={(on) =>
                        setRepositoryConfig((now) => ({ ...now, [item.key]: on }))
                      }
                      aria-label={msg(item.label)}
                      aria-describedby={`${fieldId}-${item.key}-hint`}
                    />
                  </SettingsRow>
                ))}
              </div>
            </div>
            {error && (
              <p role="alert" dir="auto" className="text-sm text-destructive wrap-anywhere">
                {error}
              </p>
            )}
          </div>
          <DialogFooter>
            {saved && !saved.is_default && (
              <Button
                type="button"
                variant="ghost"
                className="sm:me-auto"
                disabled={busy !== null}
                onClick={() => setArchiving(true)}
              >
                {msg("agent.workspace.environment.archive")}
              </Button>
            )}
            <Button type="button" variant="outline" disabled={busy !== null} onClick={onClose}>
              {msg("shared.agent.cancel")}
            </Button>
            <Button type="button" disabled={blocked} onClick={() => void save()}>
              <BusyLabel busy={busy === "save"} name="environment-save">
                {msg("datasets.rename.save")}
              </BusyLabel>
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <ConfirmDialog
        open={archiving}
        onOpenChange={setArchiving}
        title={msg("agent.workspace.environment.archive_title")}
        description={msg("agent.workspace.environment.archive_description")}
        confirmLabel={msg("agent.workspace.environment.archive")}
        cancelLabel={msg("shared.agent.cancel")}
        pending={busy === "archive"}
        onConfirm={() => void archive()}
      />
    </>
  );
}
