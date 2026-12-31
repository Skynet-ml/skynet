"use client";

import * as React from "react";

import type { ScheduledTaskInfo } from "@/features/local-engine/types";
import { parseSourceKey, type ApiSource } from "@/shared/lib/api-route";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { cn } from "@/shared/lib/utils";
import { Clock, ListBullets, Repeat } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { RemovableRow, RowList, RowPresence } from "@/shared/ui/list-motion";
import { DeleteButton } from "@/shared/ui/schedule/schedule-parts";

import { chatSchedules, sortSchedules, type ChatSchedule } from "../lib/chat-schedules";
import { refreshSchedules, useSchedules } from "../lib/chat-schedules-api";
import { readCliSchedules, stopCliSchedules, type CliSchedule } from "../lib/cli-schedules-api";
import { tasksOfChat, useEngineSchedules } from "../lib/engine-schedules";

import { TaskDelete, TaskSwitch, taskState, taskTimes } from "./engine-schedules/EngineTaskList";
import {
  ScheduleControl,
  ScheduleDelete,
  nextText,
  ruleText,
  stateText,
  useScheduleWrite,
} from "./ScheduleItem";
import { SchedulesDialog } from "./SchedulesDialog";

// More rows would push the composer down; the list of all schedules holds the rest.
const MAX_ROWS = 3;

// The server can hold a turn for a moment after its reply ends, and then has no list to give.
const REREAD_MS = 2_000;
const NO_PROMPTS: readonly CliSchedule[] = [];

/** One schedule. The question before a delete takes the place of its text and switch. */
function StripRow({ schedule, source }: { schedule: ChatSchedule; source: ApiSource }) {
  const write = useScheduleWrite();
  const row = React.useRef<HTMLElement>(null);
  // The question keeps the height of the row, so the page above the strip does not move.
  const [height, setHeight] = React.useState<number>();
  const asking = height !== undefined;
  const Kind = schedule.kind === "once" ? Clock : Repeat;
  return (
    <RemovableRow
      ref={row}
      style={{ minHeight: height }}
      // On a phone a schedule takes three lines, so the space between two schedules is larger than
      // the space between its lines.
      className="flex min-h-7 flex-wrap items-center gap-2 text-xs max-sm:py-1"
    >
      {!asking && (
        <>
          <Kind className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
          <span className="flex min-w-0 shrink grow basis-32 flex-wrap items-baseline gap-x-2">
            <span dir="auto" className="max-w-full truncate font-medium text-foreground">
              {schedule.title}
            </span>
            <span className="max-w-full truncate text-muted-foreground">{ruleText(schedule)}</span>
            <span
              className={cn(
                "max-w-full truncate",
                schedule.needs_user ? "text-foreground" : "text-muted-foreground",
              )}
            >
              {schedule.needs_user && !schedule.running
                ? `${msg("chat_schedule.needs_user")} · ${stateText(schedule)}`
                : stateText(schedule)}
            </span>
          </span>
        </>
      )}
      <span className={cn("flex max-w-full items-center gap-1.5", asking ? "w-full" : "ms-auto")}>
        {!asking && <ScheduleControl schedule={schedule} source={source} {...write} />}
        <ScheduleDelete
          schedule={schedule}
          source={source}
          iconOnly
          onAsk={(ask) => setHeight(ask ? row.current?.getBoundingClientRect().height : undefined)}
          {...write}
        />
      </span>
    </RemovableRow>
  );
}

/** One task of the local chat engine, in the same row as Skynet's own schedules. */
function TaskStripRow({ task, timeZone }: { task: ScheduledTaskInfo; timeZone: string | null }) {
  const write = useScheduleWrite();
  const [asking, setAsking] = React.useState(false);
  const Kind = task.rule.type === "interval" || task.rule.type === "fixed_time" ? Repeat : Clock;
  return (
    <RemovableRow className="flex min-h-7 flex-wrap items-center gap-2 text-xs max-sm:py-1">
      {!asking && (
        <>
          <Kind className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
          <span className="flex min-w-0 shrink grow basis-32 flex-wrap items-baseline gap-x-2">
            <span dir="auto" className="max-w-full truncate font-medium text-foreground">
              {task.title}
            </span>
            <span className="max-w-full truncate text-muted-foreground">{taskTimes(task, timeZone)}</span>
            <span className="max-w-full truncate text-muted-foreground">{taskState(task)}</span>
          </span>
        </>
      )}
      <span className={cn("flex max-w-full items-center gap-1.5", asking ? "w-full" : "ms-auto")}>
        {!asking && <TaskSwitch task={task} {...write} />}
        <TaskDelete task={task} iconOnly onAsk={setAsking} {...write} />
      </span>
    </RemovableRow>
  );
}

/** The prompts that this chat's Claude Code scheduled for itself, read as the chat opens and as each turn ends. */
function useCliSchedules(chat: string, enabled: boolean, streaming: boolean) {
  const [prompts, setPrompts] = React.useState(NO_PROMPTS);
  React.useEffect(() => {
    if (!enabled || streaming) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const read = async (again: boolean) => {
      // A failed read keeps the last list, as a running turn does.
      const next = await readCliSchedules(chat).catch(() => undefined);
      if (!live) return;
      if (next) setPrompts(next);
      else if (next === null && again) timer = setTimeout(() => void read(false), REREAD_MS);
    };
    void read(true);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [chat, enabled, streaming]);
  return [prompts, setPrompts] as const;
}

/** Names Claude's own prompts, and cancels all of them after a second click: the CLI cannot cancel only one. */
function CliPromptsHead({
  chat,
  count,
  streaming,
  onStopped,
}: {
  chat: string;
  count: number;
  streaming: boolean;
  onStopped: () => void;
}) {
  const { busy, run } = useScheduleWrite();
  const [asking, setAsking] = React.useState(false);
  const stop = async () => {
    if (!(await stopCliSchedules(chat))) throw new Error(msg("chat_schedule.cli.turn_runs"));
    onStopped();
  };
  return (
    <RemovableRow className="flex min-h-7 flex-wrap items-center gap-2 text-xs max-sm:py-1">
      {!asking && (
        <span className="min-w-0 flex-1 truncate text-muted-foreground">
          {formatMsg("chat_schedule.cli.title", { count })}
        </span>
      )}
      <span className={cn("flex max-w-full items-center", asking ? "w-full" : "ms-auto")}>
        <DeleteButton
          iconOnly
          busy={busy || streaming}
          label={msg("chat_schedule.cli.stop")}
          confirmLabel={msg("chat_schedule.cli.stop_confirm")}
          note={msg("chat_schedule.cli.stop_note")}
          onAsk={setAsking}
          onDelete={() => run(stop)}
        />
      </span>
    </RemovableRow>
  );
}

/** One prompt that Claude Code sends itself. */
function CliPromptRow({ prompt }: { prompt: CliSchedule }) {
  const Kind = prompt.recurring ? Repeat : Clock;
  return (
    <RemovableRow className="flex min-h-7 items-center gap-2 text-xs max-sm:py-1">
      <Kind className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
      <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2">
        <span
          dir="auto"
          title={prompt.prompt}
          className="max-w-full truncate font-medium text-foreground"
        >
          {prompt.prompt}
        </span>
        <span dir="auto" className="max-w-full truncate text-muted-foreground">
          {prompt.fires_at === null
            ? prompt.schedule
            : nextText(new Date(prompt.fires_at * 1000).toISOString())}
        </span>
      </span>
    </RemovableRow>
  );
}

/**
 * This chat's loops and schedules, one quiet row each, above the composer:
 * the next run or the run of now, with Stop or the switch, and Delete. Nothing shows
 * for a chat without one. In a chat on this Mac, the prompts that Claude Code
 * scheduled for itself come after them.
 */
export function ScheduleStrip({
  conversationId,
  streaming,
  onOpenChat,
  className,
}: {
  conversationId: string;
  streaming: boolean;
  onOpenChat: (conversationId: string) => void;
  className?: string;
}) {
  const { source, id } = parseSourceKey(conversationId);
  const { schedules } = useSchedules(source);
  const [listing, setListing] = React.useState(false);
  // The agent changes schedules in a turn, so the end of each turn reads them again.
  const wasStreaming = React.useRef(streaming);
  React.useEffect(() => {
    if (wasStreaming.current && !streaming) void refreshSchedules(source);
    wasStreaming.current = streaming;
  }, [streaming, source]);

  const rows = sortSchedules(chatSchedules(schedules ?? [], id));
  const [prompts, setPrompts] = useCliSchedules(id, source === "local" && isLocalMode(), streaming);
  const engine = useEngineSchedules(source);
  const tasks = tasksOfChat(engine.list?.tasks ?? [], id);
  return (
    <div className={className}>
      <RowPresence>
        {rows.length + tasks.length + prompts.length > 0 && (
          <RemovableRow
            as="section"
            key="strip"
            aria-label={msg("chat_schedule.strip")}
            className="mb-1.5 flex items-start gap-1 rounded-soft border border-border/60 bg-background px-3 py-1.5"
            data-testid="schedule-strip"
          >
            <RowList
              className="min-w-0 flex-1"
              // The next schedule takes the place of a removed one, so no gap stays to close.
              gone={() => rows.length + tasks.length < MAX_ROWS}
            >
              {tasks.slice(0, MAX_ROWS).map((task) => (
                <TaskStripRow key={`task-${task.id}`} task={task} timeZone={engine.list?.timeZone ?? null} />
              ))}
              {rows.slice(0, Math.max(0, MAX_ROWS - tasks.length)).map((schedule) => (
                <StripRow key={schedule.id} schedule={schedule} source={source} />
              ))}
              {prompts.length > 0 && (
                <CliPromptsHead
                  key="cli"
                  chat={id}
                  count={prompts.length}
                  streaming={streaming}
                  onStopped={() => setPrompts(NO_PROMPTS)}
                />
              )}
              {prompts.slice(0, MAX_ROWS).map((prompt) => (
                <CliPromptRow key={`cli-${prompt.id}`} prompt={prompt} />
              ))}
            </RowList>
            {/* The list does not hold the prompts of Claude Code. */}
            {rows.length + tasks.length > 0 && (
              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                aria-label={msg("chat_schedule.all")}
                onClick={() => setListing(true)}
              >
                <ListBullets aria-hidden />
              </Button>
            )}
          </RemovableRow>
        )}
      </RowPresence>
      <SchedulesDialog
        open={listing}
        onOpenChange={setListing}
        source={source}
        onOpenChat={onOpenChat}
      />
    </div>
  );
}
