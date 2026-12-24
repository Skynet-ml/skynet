"use client";

import * as React from "react";

import type { ApiSource } from "@/shared/lib/api-route";
import { sourceKey } from "@/shared/lib/api-route";
import { msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { ArrowSquareOut } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { Spinner } from "@/shared/ui/spinner";

import { sortSchedules } from "../lib/chat-schedules";
import { useSchedules } from "../lib/chat-schedules-api";

import { ScheduleItem } from "./ScheduleItem";

/** Every loop and scheduled chat of the user on one side, active first. */
function ScheduleList({
  source,
  onOpenChat,
}: {
  source: ApiSource;
  onOpenChat: (conversationId: string) => void;
}) {
  const { schedules, failed } = useSchedules(source);
  if (schedules === null) {
    return failed ? (
      <p role="alert" className="py-6 text-center text-sm text-destructive">
        {msg("chat_schedule.load_failed")}
      </p>
    ) : (
      <div className="flex justify-center py-6">
        <Spinner />
      </div>
    );
  }
  if (schedules.length === 0) {
    return (
      <p className="py-6 text-center text-sm text-muted-foreground">{msg("chat_schedule.empty")}</p>
    );
  }
  return (
    <ul className="max-h-[60vh] divide-y divide-border/60 overflow-y-auto">
      {sortSchedules(schedules).map((schedule) => (
        <li key={schedule.id} className="py-3 pe-1">
          <ScheduleItem
            schedule={schedule}
            source={source}
            onOpenChat={(id) => onOpenChat(sourceKey(source, id))}
          >
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={() =>
                // With a new chat for each run, the latest run is the one to read.
                onOpenChat(
                  sourceKey(source, schedule.last_conversation_id ?? schedule.conversation_id),
                )
              }
            >
              <ArrowSquareOut aria-hidden />
              {msg("chat_schedule.open_chat")}
            </Button>
          </ScheduleItem>
        </li>
      ))}
    </ul>
  );
}

/** The one place that lists all the user's loops and scheduled chats. */
export function SchedulesDialog({
  open,
  onOpenChange,
  source,
  onOpenChat,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  source: ApiSource;
  onOpenChat: (conversationId: string) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-xl">
        <DialogTitleRow title={msg("chat_schedule.all")} description={msg("chat_schedule.all_hint")} />
        <ScheduleList
          source={source}
          onOpenChat={(id) => {
            onOpenChange(false);
            onOpenChat(id);
          }}
        />
      </DialogContent>
    </Dialog>
  );
}
