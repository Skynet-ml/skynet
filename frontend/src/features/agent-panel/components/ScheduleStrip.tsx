"use client";

import * as React from "react";

import { parseSourceKey, type ApiSource } from "@/shared/lib/api-route";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Clock, ListBullets, Repeat } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

import { chatSchedules, sortSchedules, type ChatSchedule } from "../lib/chat-schedules";
import { refreshSchedules, useSchedules } from "../lib/chat-schedules-api";

import {
  ScheduleControl,
  ScheduleDelete,
  ruleText,
  stateText,
  useScheduleWrite,
} from "./ScheduleItem";
import { SchedulesDialog } from "./SchedulesDialog";

// More rows would push the composer down; the list of all schedules holds the rest.
const MAX_ROWS = 3;

/** The controls at the end of a row. */
function RowActions({ schedule, source }: { schedule: ChatSchedule; source: ApiSource }) {
  const write = useScheduleWrite();
  return (
    <span className="ms-auto flex max-w-full items-center gap-1.5">
      <ScheduleControl schedule={schedule} source={source} {...write} />
      <ScheduleDelete schedule={schedule} source={source} iconOnly {...write} />
    </span>
  );
}

/**
 * This chat's loops and schedules, one quiet row each, above the composer:
 * the next run or the run of now, with Stop or the switch, and Delete. Nothing shows
 * for a chat without one.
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
  if (rows.length === 0 && !listing) return null;
  return (
    <div className={className}>
      {rows.length > 0 && (
        <section
          aria-label={msg("chat_schedule.strip")}
          className={cn(
            "mb-1.5 flex gap-1 rounded-lg border border-border/60 bg-background px-3 py-1.5",
            // With more rows the list button stays beside the first one.
            rows.length === 1 ? "items-center" : "items-start",
          )}
          data-testid="schedule-strip"
        >
          <ul className="min-w-0 flex-1">
            {rows.slice(0, MAX_ROWS).map((schedule) => {
              const Kind = schedule.kind === "once" ? Clock : Repeat;
              return (
                <li
                  key={schedule.id}
                  className="flex min-h-7 flex-wrap items-center gap-2 text-xs"
                >
                  <Kind className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
                  <span className="flex min-w-0 shrink grow basis-32 flex-wrap items-baseline gap-x-2">
                    <span dir="auto" className="max-w-full truncate font-medium text-foreground">
                      {schedule.title}
                    </span>
                    <span className="max-w-full truncate text-muted-foreground">
                      {ruleText(schedule)}
                    </span>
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
                  <RowActions schedule={schedule} source={source} />
                </li>
              );
            })}
          </ul>
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            aria-label={msg("chat_schedule.all")}
            onClick={() => setListing(true)}
          >
            <ListBullets aria-hidden />
          </Button>
        </section>
      )}
      <SchedulesDialog
        open={listing}
        onOpenChange={setListing}
        source={source}
        onOpenChat={onOpenChat}
      />
    </div>
  );
}
