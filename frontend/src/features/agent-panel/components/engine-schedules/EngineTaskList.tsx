"use client";

import * as React from "react";

import { knownEngineChat, onEngineChats } from "@/features/local-engine/chats";
import type { ScheduledTaskInfo } from "@/features/local-engine/types";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { browserTimeZone, defaultRule } from "@/shared/lib/schedule-rule";
import { ArrowSquareOut, Clock, ListBullets, PencilSimple, Plus, Repeat } from "@/shared/ui/icons";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { Badge } from "@/shared/ui/primitives/badge";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { describeSchedule, formatWhen } from "@/shared/ui/schedule/schedule-editor";
import { DeleteButton, RunNowButton, ScheduleLoadError, ScheduleState } from "@/shared/ui/schedule/schedule-parts";
import { Bone } from "@/shared/ui/skeleton";

import { EVERY_DAY, type TaskDraft } from "../../lib/engine-schedule-draft";
import { retryEngineSchedules, type EngineSchedules } from "../../lib/engine-schedules";
import { ScheduleComputerContext, useScheduleCalls } from "../../lib/schedule-computer";
import { nextText, repeatText, useScheduleWrite } from "../ScheduleItem";
import { DeliveriesDialog } from "./DeliveriesDialog";
import { EngineTaskEditor } from "./EngineTaskEditor";
import { WebhookAddressDialog } from "./WebhookFields";

/** Changes a task. The error has the words for the toast. */
function useTaskAction() {
  const { call, failure } = useScheduleCalls();
  return (method: string, ...args: unknown[]) =>
    call<void>(method, ...args).catch((error: unknown) => {
      throw new Error(failure(error));
    });
}

/** When a task runs, in words. */
export function taskTimes({ rule }: ScheduledTaskInfo, timeZone: string | null): string {
  const zone = timeZone ?? browserTimeZone();
  if (rule.type === "webhook") return msg("engine_schedule.when.webhook");
  if (rule.type === "once") return `${msg("chat_schedule.once")} · ${formatWhen(rule.at)}`;
  if (rule.type === "interval") {
    return repeatText({ kind: "interval", interval_seconds: rule.everyMs / 1000, rule: null, timezone: zone });
  }
  const daily = rule.weekdays.length === 0 || rule.weekdays.length === 7;
  return describeSchedule({
    ...defaultRule(zone),
    frequency: daily ? "daily" : "weekly",
    every: 1,
    time: rule.time.padStart(5, "0"),
    // The engine's week starts on Sunday, and Skynet's rule on Monday.
    weekdays: daily ? [] : rule.weekdays.map((day) => (day + 6) % 7).sort((a, b) => a - b),
  });
}

/** What a task does now or next, in words. */
export function taskState(task: ScheduledTaskInfo): string {
  if (task.lastRunStatus === "running") return msg("chat_schedule.running");
  if (task.lastRunStatus === "queued") return msg("chat_schedule.run_waits");
  if (task.blocked) return msg("engine_schedule.blocked");
  if (!task.enabled) return msg("chat_schedule.status.paused");
  if (task.rule.type === "webhook") return msg("engine_schedule.listening");
  return task.nextRunAt ? nextText(task.nextRunAt) : msg("engine_schedule.not_scheduled");
}

/** The switch of one task. */
export function TaskSwitch({
  task,
  busy,
  moved,
  run,
}: { task: ScheduledTaskInfo } & ReturnType<typeof useScheduleWrite>) {
  const act = useTaskAction();
  const { may } = useScheduleCalls();
  return (
    <Switch
      checked={moved ?? task.enabled}
      disabled={(busy && moved === null) || !may("setEnabled")}
      aria-busy={moved !== null || undefined}
      aria-label={msg("continuous_tab.toggle")}
      onCheckedChange={(on) => {
        if (busy) return;
        run(
          () => act("setEnabled", task.id, on),
          on ? "continuous_tab.toast.resumed" : "continuous_tab.toast.paused",
          on,
        );
      }}
    />
  );
}

/** Deletes one task after a second click. */
export function TaskDelete({
  task,
  busy,
  run,
  iconOnly,
  onAsk,
}: {
  task: ScheduledTaskInfo;
  iconOnly?: boolean;
  onAsk?: (asking: boolean) => void;
} & ReturnType<typeof useScheduleWrite>) {
  const act = useTaskAction();
  const { may } = useScheduleCalls();
  if (!may("remove")) return null;
  return (
    <DeleteButton
      busy={busy}
      iconOnly={iconOnly}
      onAsk={onAsk}
      note={msg("engine_schedule.delete_note")}
      onDelete={() => run(() => act("remove", task.id), "continuous_tab.toast.deleted")}
    />
  );
}

function useChatTitle(id: string | null): string | null {
  const read = () => (id ? knownEngineChat(id)?.title || null : null);
  return React.useSyncExternalStore(onEngineChats, read, () => null);
}

function TaskRow({
  task,
  timeZone,
  onEdit,
  onDeliveries,
  onOpenChat,
}: {
  task: ScheduledTaskInfo;
  timeZone: string | null;
  onEdit: () => void;
  onDeliveries: () => void;
  onOpenChat: (chatId: string) => void;
}) {
  const write = useScheduleWrite();
  const act = useTaskAction();
  const { may } = useScheduleCalls();
  const webhook = task.rule.type === "webhook";
  const Kind = webhook || task.rule.type === "once" ? Clock : Repeat;
  const chat = task.destination === "new_thread" ? null : task.chatId;
  const maker = task.createdInChatId === chat ? null : task.createdInChatId;
  const makerTitle = useChatTitle(maker);
  const runs = task.lastRunStatus === "running" || task.lastRunStatus === "queued";
  return (
    <div className="w-full space-y-1.5 text-start" data-task={task.id}>
      <div className="flex items-center gap-2">
        <Kind className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <span dir="auto" className="min-w-0 flex-1 truncate text-sm font-medium text-foreground">
          {task.title}
        </span>
        {(task.lastRunStatus === "succeeded" || task.lastRunStatus === "failed") && (
          <Badge size="sm" variant={task.lastRunStatus === "failed" ? "destructive" : "secondary"}>
            {msg(task.lastRunStatus === "failed" ? "continuous_tab.cycle.failed" : "chat_schedule.outcome.ok")}
          </Badge>
        )}
      </div>
      {task.prompt.trim() !== task.title.trim() && (
        <p dir="auto" className="line-clamp-2 text-xs whitespace-pre-wrap text-foreground/70">
          {task.prompt}
        </p>
      )}
      <p className="text-xs text-muted-foreground">{taskTimes(task, timeZone)}</p>
      <div role="status">
        <ScheduleState tone={task.enabled && !task.blocked ? "success" : "muted"} label={taskState(task)}>
          <span className="flex shrink-0 items-center gap-2">
            {!webhook && may("runNow") && (
              <RunNowButton
                disabled={write.busy || runs || task.blocked}
                onRun={() => write.run(() => act("runNow", task.id), "chat_schedule.toast.run_now")}
              />
            )}
            <TaskSwitch task={task} {...write} />
          </span>
        </ScheduleState>
      </div>
      {task.lastRunError && (
        <p dir="auto" className="line-clamp-3 text-xs text-destructive">
          {task.lastRunError}
        </p>
      )}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <TaskDelete task={task} {...write} />
        <span className="flex flex-wrap items-center gap-1">
          {webhook && may("deliveries") && (
            <Button type="button" variant="ghost" size="xs" onClick={onDeliveries}>
              <ListBullets aria-hidden />
              {msg("engine_schedule.deliveries")}
            </Button>
          )}
          {(may("save") || (task.webhook?.url && may("rotateWebhook"))) && (
            <Button type="button" variant="ghost" size="xs" onClick={onEdit}>
              <PencilSimple aria-hidden />
              {msg("continuous_tab.schedule.edit")}
            </Button>
          )}
          {chat && (
            <Button type="button" variant="ghost" size="xs" onClick={() => onOpenChat(chat)}>
              <ArrowSquareOut aria-hidden />
              {msg("chat_schedule.open_chat")}
            </Button>
          )}
        </span>
      </div>
      {maker && makerTitle && (
        <button
          type="button"
          className="max-w-full truncate text-start text-xs text-muted-foreground hover:text-foreground hover:underline"
          onClick={() => onOpenChat(maker)}
        >
          {msg("engine_schedule.made_in", { title: makerTitle })}
        </button>
      )}
    </div>
  );
}

const TEMPLATES: ReadonlyArray<{ title: MessageKey; prompt: MessageKey; draft: Partial<TaskDraft> }> = [
  {
    title: "engine_schedule.template.dependencies",
    prompt: "engine_schedule.template.dependencies_prompt",
    draft: { mode: "fixed_time", time: "02:00", weekdays: EVERY_DAY },
  },
  {
    title: "engine_schedule.template.issues",
    prompt: "engine_schedule.template.issues_prompt",
    draft: { mode: "fixed_time", time: "09:30", weekdays: [1, 2, 3, 4, 5] },
  },
  {
    title: "engine_schedule.template.tests",
    prompt: "engine_schedule.template.tests_prompt",
    draft: { mode: "interval", minutes: 360 },
  },
];

type Open = { kind: "edit"; id: string; last: ScheduledTaskInfo } | { kind: "new"; template?: Partial<TaskDraft> } | { kind: "deliveries"; task: ScheduledTaskInfo };

/** The scheduled tasks of the local chat engine, with the editor for them. */
export function EngineTaskList({
  schedules: { state, list },
  problem,
  onRetry = retryEngineSchedules,
  onOpenChat,
}: {
  schedules: EngineSchedules;
  /** Why the tasks did not come, when that is known. */
  problem?: string | null;
  onRetry?: () => void;
  onOpenChat: (chatId: string) => void;
}) {
  const [open, setOpen] = React.useState<Open | null>(null);
  const close = () => setOpen(null);
  const computer = React.useContext(ScheduleComputerContext);
  const { may } = useScheduleCalls();
  if (state === "none") return null;
  // An open editor must not close and lose its text when the stream breaks, so it renders in every state.
  const live = open?.kind === "edit" ? list?.tasks.find((task) => task.id === open.id) : undefined;
  return (
    <section aria-label={msg("engine_schedule.section")} className="space-y-2">
      {state === "failed" ? (
        <ScheduleLoadError text={problem ?? msg("chat_schedule.load_failed")} onRetry={onRetry} />
      ) : !list ? (
        <SkeletonStatus>
          <div className="space-y-2 py-3">
            <Bone className="h-5 w-40" />
            <Bone className="h-4 w-full" />
          </div>
        </SkeletonStatus>
      ) : (
        <>
          {may("save") && (
            <Button type="button" variant="outline" size="sm" onClick={() => setOpen({ kind: "new" })}>
              <Plus aria-hidden />
              {msg("engine_schedule.new_title")}
            </Button>
          )}
          {list.tasks.length === 0 && !may("save") ? (
            <p className="text-sm text-muted-foreground">{msg("chat_schedule.empty")}</p>
          ) : list.tasks.length === 0 ? (
            <ul className="divide-y divide-border/60">
              {TEMPLATES.map(({ title, prompt, draft }) => (
                <li key={title}>
                  <button
                    type="button"
                    className="w-full px-1 py-2 text-start hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                    onClick={() =>
                      setOpen({ kind: "new", template: { ...draft, title: msg(title), prompt: msg(prompt) } })
                    }
                  >
                    <span className="block text-sm font-medium">{msg(title)}</span>
                    <span className="block text-xs text-muted-foreground">{msg(prompt)}</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <RowList className="divide-y divide-border/60">
              {list.tasks.map((task) => (
                <RemovableRow key={task.id} className="py-3 pe-1">
                  <TaskRow
                    task={task}
                    timeZone={list.timeZone}
                    onEdit={() => setOpen({ kind: "edit", id: task.id, last: task })}
                    onDeliveries={() => setOpen({ kind: "deliveries", task })}
                    onOpenChat={onOpenChat}
                  />
                </RemovableRow>
              ))}
            </RowList>
          )}
          <p className="text-xs text-muted-foreground">
            {computer
              ? msg("computer_links.schedules.note", { name: computer.name })
              : msg("chat_schedule.app_open")}
          </p>
        </>
      )}
      {open?.kind === "new" && (
        <EngineTaskEditor
          task={null}
          gone={false}
          template={open.template}
          timeZone={list?.timeZone ?? null}
          onClose={close}
        />
      )}
      {open?.kind === "edit" && !may("save") && <WebhookAddressDialog task={live ?? open.last} onClose={close} />}
      {open?.kind === "edit" && may("save") && (
        <EngineTaskEditor
          task={live ?? open.last}
          gone={list !== null && !live}
          timeZone={list?.timeZone ?? null}
          onClose={close}
        />
      )}
      {open?.kind === "deliveries" && <DeliveriesDialog task={open.task} onClose={close} />}
    </section>
  );
}
