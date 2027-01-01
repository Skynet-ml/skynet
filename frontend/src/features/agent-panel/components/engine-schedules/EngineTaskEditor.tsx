"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { useOwnFolderPicker } from "@/features/computer-links/wsl-folders";
import { knownEngineChats, onEngineChats } from "@/features/local-engine/chats";
import type { ScheduledTaskInfo, ScheduleDestination, WorktreesApi } from "@/features/local-engine/types";
import { clampMode, ManagedNote, useAllowedModes, useManagedPolicy } from "@/features/managed-policy";
import { useCanPickFolder } from "@/shared/hooks/use-can-pick-folder";
import { worktreeOptions, type WorktreeOptions } from "@/shared/lib/api";
import { CHAT_MODE_LABEL, type ChatMode } from "@/shared/lib/chat-mode";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { browserTimeZone, weekdayNames, weekdayOrder } from "@/shared/lib/schedule-rule";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { FolderOpen } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { NumberInput } from "@/shared/ui/number-input";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Switch } from "@/shared/ui/primitives/switch";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { TimePicker } from "@/shared/ui/schedule/time-picker";
import { BusyLabel } from "@/shared/ui/spinner";

import {
  DEFAULT_WEBHOOK_PROMPT,
  draftInput,
  EMPTY_DRAFT,
  nextHour,
  rebaseDraft,
  taskDraft,
  type DraftProblem,
  type ScheduleMode,
  type TaskDraft,
} from "../../lib/engine-schedule-draft";
import { PERMISSION_MODES } from "../../lib/engine-turn-input";
import { ScheduleComputerContext, useScheduleCalls } from "../../lib/schedule-computer";
import { Choice } from "./Choice";
import { Field } from "./Field";
import { TaskModelMenu, useTaskModels } from "./TaskModelMenu";
import { WebhookFields } from "./WebhookFields";

const MODES: readonly ScheduleMode[] = ["fixed_time", "once", "interval", "webhook"];
const DESTINATIONS: readonly ScheduleDestination[] = ["new_thread", "continue", "fresh_session"];
const WORKSPACES: ReadonlyArray<TaskDraft["workspace"]> = ["worktree", "root", "existing_worktree"];
const PROBLEM_KEYS: Record<DraftProblem, MessageKey> = {
  incomplete: "engine_schedule.problem.incomplete",
  checkout: "engine_schedule.problem.checkout",
  interval: "engine_schedule.problem.interval",
  time: "continuous_tab.schedule.problem.time",
  date: "engine_schedule.problem.date",
  date_gap: "engine_schedule.problem.date_gap",
  max_age: "engine_schedule.problem.max_age",
  replay_key: "engine_schedule.problem.key",
  coalesce_key: "engine_schedule.problem.key",
  coalesce_window: "engine_schedule.problem.window",
  filter: "engine_schedule.problem.filter",
  signature_header: "engine_schedule.problem.header",
  secret: "engine_schedule.problem.secret",
};
// Radix has no empty value, and no branch can have a space in its name.
const DEFAULT_BRANCH = "default branch";
const FIRST_RUN = "first run";

const lastPart = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() ?? path;
const noChats: ReturnType<typeof knownEngineChats> = [];

const NO_BRANCHES: WorktreeOptions = { git: false, current_branch: null, default_base: null, branches: [] };
type BranchRow = Awaited<ReturnType<WorktreesApi["listRefs"]>>[number];

/**
 * The branches of a folder. Null while they load; a failed read on this computer gives an empty list.
 * A linked computer that did not answer gives a problem: its default branch is then not known, so no task can save.
 */
function useBranches(folder: string) {
  const { call, failure } = useScheduleCalls();
  const linked = React.useContext(ScheduleComputerContext) !== null;
  const [read, setRead] = React.useState<{ folder: string; options: WorktreeOptions | null; problem?: string } | null>(
    null,
  );
  const [attempt, setAttempt] = React.useState(0);
  React.useEffect(() => {
    if (!folder) return;
    let live = true;
    const work = linked
      ? call<readonly BranchRow[]>("branches", folder).then((rows) => ({
          ...NO_BRANCHES,
          git: rows.length > 0,
          default_base: rows.find((row) => row.current)?.name ?? null,
          branches: rows.map(({ name, current, isDefault, isRemote, worktreePath }) => ({
            name,
            current,
            default: isDefault,
            remote: isRemote,
            worktree_path: worktreePath,
          })),
        }))
      : worktreeOptions(folder).catch(() => NO_BRANCHES);
    work.then(
      (options) => live && setRead({ folder, options }),
      (error: unknown) => live && setRead({ folder, options: null, problem: failure(error) }),
    );
    return () => {
      live = false;
    };
  }, [folder, linked, call, failure, attempt]);
  const mine = read?.folder === folder ? read : null;
  return {
    branches: mine?.options ?? null,
    problem: mine?.problem ?? null,
    retry: () => {
      setRead(null);
      setAttempt((count) => count + 1);
    },
  };
}

/** Make a scheduled task or change one. */
export function EngineTaskEditor({
  task,
  gone,
  template,
  timeZone,
  onClose,
}: {
  /** The live task; null for a new one. */
  task: ScheduledTaskInfo | null;
  /** Another view deleted the task while this one was open. */
  gone: boolean;
  template?: Partial<TaskDraft>;
  /** The time zone of the computer that runs the task. */
  timeZone: string | null;
  onClose: () => void;
}) {
  const id = React.useId();
  const { call, failure } = useScheduleCalls();
  const linked = React.useContext(ScheduleComputerContext) !== null;
  const ownChats = React.useSyncExternalStore(onEngineChats, knownEngineChats, () => noChats);
  const [session, setSession] = React.useState(() => {
    const opened: TaskDraft = task
      ? taskDraft(task)
      : { ...EMPTY_DRAFT, ...template, folder: (!linked && ownChats.find((chat) => chat.folder)?.folder) || "" };
    return { task, base: opened, draft: opened };
  });
  const { draft } = session;
  if (task && task !== session.task) {
    const base = taskDraft(task);
    setSession({ task, base, draft: rebaseDraft(session.base, draft, base) });
  }
  const noWebhooks = useManagedPolicy("limits.webhookTasks");
  // The engine refuses such a task too. One that is off can still be saved.
  const refused = noWebhooks !== null && draft.mode === "webhook" && draft.enabled;
  const [problem, setProblem] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);
  const change = (patch: Partial<TaskDraft>) => {
    setProblem(null);
    setSession((now) => ({ ...now, draft: { ...now.draft, ...patch } }));
  };
  const models = useTaskModels((model) =>
    setSession((now) => (now.draft.model ? now : { ...now, draft: { ...now.draft, model } })),
  );
  const chats = linked
    ? (models.choices?.chats ?? []).map((chat) => ({ ...chat, archived: false, sideChat: false }))
    : ownChats;
  // The folders of a linked computer come later, and a folder that the person picked stays.
  const firstFolder = models.choices?.folders[0];
  if (firstFolder && !draft.folder) {
    setSession((now) => (now.draft.folder ? now : { ...now, draft: { ...now.draft, folder: firstFolder } }));
  }
  const branchRead = useBranches(draft.workspace === "worktree" ? draft.folder : "");
  const branches = branchRead.branches;
  const unread = models.problem ?? branchRead.problem;
  const defaultBranch =
    branches?.branches.find((branch) => branch.default && !branch.remote)?.name ?? branches?.default_base ?? "main";
  // Until the branches load, the default would save as `main`.
  const waits = draft.workspace === "worktree" && !draft.baseRef && !!draft.folder && branches === null;

  // The folder window shows the folders of this computer only.
  const canPick = useCanPickFolder() && !linked;
  // The engine keeps the chat of a task while its folder stays the same.
  const boundChat = (folder: string) => (task && folder === task.folder ? task.chatId : null);
  const setFolder = (folder: string) => {
    if (folder === draft.folder) return;
    // The chat, the branch and the checkout belong to the old folder.
    change({
      folder,
      chatId: draft.destination === "new_thread" ? null : boundChat(folder),
      baseRef: "",
      worktreePath: "",
      ...(draft.workspace === "existing_worktree" && { workspace: "worktree" }),
    });
  };
  const pickOwnFolder = useOwnFolderPicker(draft.folder);
  const pickFolder = async () => {
    try {
      const path = await pickOwnFolder();
      if (path) setFolder(path);
    } catch {
      toast.error(msg("submit.v2.repo.folder.pick_failed"));
    }
  };

  const folders = [...new Set([draft.folder, ...(models.choices?.folders ?? []), ...chats.map((chat) => chat.folder)])].filter(Boolean);
  const inFolder = chats.filter(
    (chat) =>
      chat.id === draft.chatId || (chat.folder === draft.folder && !chat.archived && !chat.sideChat),
  );
  const chatMissing = draft.chatId && !inFolder.some((chat) => chat.id === draft.chatId);
  const branchNames = [
    ...new Set([draft.baseRef, ...(branches?.branches ?? []).map((branch) => branch.name)]),
  ].filter(Boolean);
  const locale = getActiveIntlLocale();
  const days = weekdayNames(locale, "short");
  const dayNames = weekdayNames(locale, "long");
  const permission = (Object.keys(PERMISSION_MODES) as ChatMode[]).find(
    (mode) => PERMISSION_MODES[mode] === draft.permissionMode,
  );
  // The engine refuses a task above the limit of the organization, so the form lowers it, as T3 does.
  const { allowed } = useAllowedModes(true);
  const shownPermission = permission && clampMode(permission, allowed);

  const save = async () => {
    const result = draftInput(
      shownPermission ? { ...draft, permissionMode: PERMISSION_MODES[shownPermission] } : draft,
      task,
      defaultBranch,
    );
    if ("problem" in result) {
      setProblem(msg(PROBLEM_KEYS[result.problem], { example: "{{body.id}}" }));
      return;
    }
    setBusy(true);
    setProblem(null);
    try {
      await call("save", result.input);
      onClose();
    } catch (error) {
      setProblem(failure(error));
      setBusy(false);
    }
  };

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="sm:max-w-xl">
        <DialogTitleRow
          title={msg(draft.id ? "engine_schedule.edit_title" : "engine_schedule.new_title")}
          description={msg("engine_schedule.description")}
        />
        <form
          className="flex min-w-0 flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            // A dialog inside a page form must not send that form too.
            event.stopPropagation();
            if (!busy && !gone && !waits && !refused) void save();
          }}
        >
          <fieldset
            disabled={busy}
            className="flex max-h-[60vh] min-w-0 flex-col gap-4 overflow-y-auto px-1 py-0.5 edge-fade-y"
          >
            <Field htmlFor={`${id}-title`} label={msg("engine_schedule.name")}>
              <Input
                id={`${id}-title`}
                dir="auto"
                maxLength={500}
                value={draft.title}
                placeholder={msg("engine_schedule.name_example")}
                onChange={(event) => change({ title: event.target.value })}
              />
            </Field>

            <Field htmlFor={`${id}-prompt`} label={msg("engine_schedule.prompt")}>
              <Textarea
                id={`${id}-prompt`}
                dir="auto"
                rows={4}
                className="max-h-64 overflow-y-auto"
                value={draft.prompt}
                placeholder={msg("engine_schedule.prompt_example")}
                onChange={(event) => change({ prompt: event.target.value })}
              />
            </Field>

            <Field htmlFor={`${id}-mode`} label={msg("engine_schedule.when")}>
              <Choice
                id={`${id}-mode`}
                value={draft.mode}
                options={MODES.map((mode) => ({
                  value: mode,
                  text: msg(`engine_schedule.when.${mode}`),
                  disabled: mode === "webhook" && draft.mode !== mode && noWebhooks !== null,
                }))}
                onChange={(mode) =>
                  change({
                    mode,
                    ...(mode === "once" && !draft.runAt && { runAt: nextHour(Date.now()) }),
                    ...(mode === "webhook" && !draft.prompt.trim() && { prompt: DEFAULT_WEBHOOK_PROMPT }),
                  })
                }
              />
              {noWebhooks && (
                <ManagedNote
                  policy={noWebhooks}
                  text={msg(
                    draft.mode === "webhook" ? "managed_policy.webhook_task_fix" : "managed_policy.webhook_tasks",
                    { organization: noWebhooks.organization },
                  )}
                />
              )}
            </Field>
            {draft.mode === "interval" && (
              <Field htmlFor={`${id}-minutes`} label={msg("engine_schedule.minutes")}>
                <NumberInput
                  id={`${id}-minutes`}
                  value={draft.minutes}
                  min={1}
                  onChange={(minutes) => change({ minutes })}
                  onClear={() => change({ minutes: "" })}
                />
              </Field>
            )}
            {draft.mode === "fixed_time" && (
              <>
                <Field
                  htmlFor={`${id}-time`}
                  label={msg("continuous_tab.schedule.at")}
                  hint={((linked && timeZone) || browserTimeZone()).replaceAll("_", " ")}
                >
                  <TimePicker id={`${id}-time`} value={draft.time} onChange={(time) => change({ time })} />
                </Field>
                <Field label={msg("engine_schedule.days")}>
                  <div className="flex flex-wrap gap-1">
                    {weekdayOrder(locale).map((monday) => {
                      const day = (monday + 1) % 7;
                      const on = draft.weekdays.includes(day);
                      return (
                        <Button
                          key={day}
                          type="button"
                          size="xs"
                          variant={on ? "default" : "outline"}
                          aria-pressed={on}
                          aria-label={dayNames[monday]}
                          onClick={() =>
                            change({
                              weekdays: on
                                ? draft.weekdays.filter((each) => each !== day)
                                : [...draft.weekdays, day],
                            })
                          }
                        >
                          {days[monday]}
                        </Button>
                      );
                    })}
                  </div>
                </Field>
              </>
            )}
            {draft.mode === "once" && (
              <Field
                htmlFor={`${id}-at`}
                label={msg("continuous_tab.schedule.at")}
                hint={browserTimeZone().replaceAll("_", " ")}
              >
                <Input
                  id={`${id}-at`}
                  type="datetime-local"
                  dir="ltr"
                  value={draft.runAt}
                  onChange={(event) => change({ runAt: event.target.value })}
                />
              </Field>
            )}
            {draft.mode === "webhook" && !refused && (
              <WebhookFields draft={draft} task={task} onChange={change} />
            )}

            <Field htmlFor={`${id}-folder`} label={msg("engine_schedule.folder")}>
              <div className="flex items-center gap-1">
                <Choice
                  id={`${id}-folder`}
                  value={draft.folder}
                  placeholder={msg("engine_schedule.folder_pick")}
                  options={folders.map((folder) => ({
                    value: folder,
                    text: (
                      <span className="min-w-0 truncate" title={folder}>
                        <bdi>{lastPart(folder)}</bdi>
                        {folders.some((each) => each !== folder && lastPart(each) === lastPart(folder)) && (
                          <bdi dir="ltr" className="ms-2 text-xs text-muted-foreground">
                            {folder}
                          </bdi>
                        )}
                      </span>
                    ),
                  }))}
                  onChange={setFolder}
                />
                {canPick && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-sm"
                    aria-label={msg("agent.workspace.choose_folder")}
                    onClick={() => void pickFolder()}
                  >
                    <FolderOpen className="size-4" aria-hidden />
                  </Button>
                )}
              </div>
            </Field>

            <Field
              htmlFor={`${id}-destination`}
              label={msg("engine_schedule.destination")}
              hint={draft.destination === "new_thread" ? undefined : msg("engine_schedule.destination.note")}
            >
              <Choice
                id={`${id}-destination`}
                value={draft.destination}
                options={DESTINATIONS.map((each) => ({
                  value: each,
                  text: msg(each === "new_thread" ? "chat_schedule.new_chat" : `engine_schedule.destination.${each}`),
                }))}
                onChange={(destination) =>
                  change({
                    destination,
                    ...(destination !== "new_thread" && { chatId: draft.chatId ?? boundChat(draft.folder) }),
                    ...(destination === "new_thread" && {
                      chatId: null,
                      // The checkout of a chat is not a safe place for new chats.
                      ...(draft.chatId && draft.workspace === "root" && { workspace: "worktree" }),
                    }),
                  })
                }
              />
              {draft.destination !== "new_thread" && (
                <Choice
                  label={msg("engine_schedule.destination.chat")}
                  value={draft.chatId ?? FIRST_RUN}
                  options={[
                    // The engine keeps the chat that the first run made, so this is only a start.
                    ...(boundChat(draft.folder) ? [] : [{ value: FIRST_RUN, text: msg("engine_schedule.destination.first_run") }]),
                    ...(chatMissing
                      ? [{ value: draft.chatId ?? "", text: msg("agent.slash.untitled") }]
                      : []),
                    ...inFolder.map((chat) => ({
                      value: chat.id,
                      text: <bdi className="truncate">{chat.title || msg("agent.slash.untitled")}</bdi>,
                    })),
                  ]}
                  onChange={(chat) => {
                    // The engine runs the task with the model of the chat.
                    const model = inFolder.find((each) => each.id === chat)?.model;
                    change({ chatId: chat === FIRST_RUN ? null : chat, ...(model && { model }) });
                  }}
                />
              )}
            </Field>
            {draft.destination === "continue" && (
              <Field htmlFor={`${id}-send`} label={msg("engine_schedule.send")}>
                <Choice
                  id={`${id}-send`}
                  value={draft.sendMode}
                  options={(["queue", "auto"] as const).map((each) => ({
                    value: each,
                    text: msg(`engine_schedule.send.${each}`),
                  }))}
                  onChange={(sendMode) => change({ sendMode })}
                />
              </Field>
            )}

            {/* A chat that exists has its own workspace and model, and the engine uses those. */}
            {!draft.chatId && (
              <>
                <Field htmlFor={`${id}-workspace`} label={msg("engine_schedule.workspace")}>
                  <Choice
                    id={`${id}-workspace`}
                    value={draft.workspace}
                    options={WORKSPACES.map((each) => ({
                      value: each,
                      text: msg(`engine_schedule.workspace.${each}`),
                    }))}
                    onChange={(workspace) => change({ workspace })}
                  />
                </Field>
                {draft.workspace === "worktree" && (
                  <>
                    <Field htmlFor={`${id}-branch`} label={msg("engine_schedule.branch")}>
                      <Choice
                        id={`${id}-branch`}
                        value={draft.baseRef || DEFAULT_BRANCH}
                        options={[
                          {
                            value: DEFAULT_BRANCH,
                            text: waits
                              ? msg("share.loading")
                              : msg("engine_schedule.branch.default", { branch: defaultBranch }),
                          },
                          ...branchNames.map((name) => ({ value: name, text: <bdi dir="ltr">{name}</bdi> })),
                        ]}
                        onChange={(name) => change({ baseRef: name === DEFAULT_BRANCH ? "" : name })}
                      />
                    </Field>
                    <label className="flex items-center justify-between gap-3 text-sm">
                      {msg("engine_schedule.branch.origin")}
                      <Switch
                        checked={draft.startFromOrigin}
                        onCheckedChange={(startFromOrigin) => change({ startFromOrigin })}
                      />
                    </label>
                  </>
                )}
                {draft.workspace === "existing_worktree" && (
                  <Field htmlFor={`${id}-checkout`} label={msg("engine_schedule.checkout")}>
                    <Input
                      id={`${id}-checkout`}
                      dir="ltr"
                      value={draft.worktreePath}
                      placeholder="/path/to/checkout"
                      onChange={(event) => change({ worktreePath: event.target.value })}
                    />
                  </Field>
                )}
              </>
            )}

            <Field
              label={msg("agent.model_menu.model")}
              hint={draft.chatId ? msg("engine_schedule.model_of_chat") : undefined}
            >
              {!draft.chatId && (
                <TaskModelMenu {...models.menu} model={draft.model} onChange={(model) => change({ model })} />
              )}
            </Field>
            <Field htmlFor={`${id}-permission`} label={msg("engine_schedule.permission")}>
              <Choice
                id={`${id}-permission`}
                value={shownPermission ?? ""}
                options={allowed.map((mode) => ({ value: mode, text: CHAT_MODE_LABEL[mode]() }))}
                onChange={(mode) => change({ permissionMode: PERMISSION_MODES[mode] })}
              />
            </Field>

            <Field
              htmlFor={`${id}-gate`}
              label={msg("engine_schedule.gate")}
              hint={msg("engine_schedule.gate.hint")}
            >
              <Textarea
                id={`${id}-gate`}
                dir="ltr"
                rows={2}
                maxLength={20_000}
                spellCheck={false}
                className="font-mono text-xs"
                value={draft.gateScript}
                placeholder={'test -n "$(git status --porcelain)"'}
                onChange={(event) => change({ gateScript: event.target.value })}
              />
            </Field>
            <label className="flex items-center justify-between gap-3 text-sm">
              {msg("chat_schedule.status.active")}
              <Switch checked={draft.enabled} onCheckedChange={(enabled) => change({ enabled })} />
            </label>
          </fieldset>
          {unread && (
            <InlineErrorRow
              message={unread}
              action={
                <RetryIconButton
                  label={msg("notifications.retry")}
                  onClick={() => {
                    if (models.problem) models.menu.retry();
                    if (branchRead.problem) branchRead.retry();
                  }}
                />
              }
            />
          )}
          {(gone || problem) && (
            <p role="alert" className="text-xs text-[var(--danger)]">
              {gone ? msg("engine_schedule.problem.gone") : problem}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" disabled={busy} onClick={onClose}>
              {msg("continuous_tab.schedule.cancel")}
            </Button>
            <Button type="submit" disabled={busy || gone || waits || refused}>
              <BusyLabel name="engine-schedule-save" busy={busy}>
                {msg("continuous_tab.schedule.save")}
              </BusyLabel>
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
