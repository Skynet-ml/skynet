"use client";

import * as React from "react";

import type { ApiSource } from "@/shared/lib/api-route";
import { sourceKey } from "@/shared/lib/api-route";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { cn } from "@/shared/lib/utils";
import { useWait } from "@/shared/hooks/use-wait";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { ArrowSquareOut } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import {
  ActionBone,
  ScheduleLoadError,
  ScheduleStateBone,
  SettingRowBone,
} from "@/shared/ui/schedule/schedule-parts";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { IconBone, Skeleton, TextBone } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";

import { sortSchedules } from "../lib/chat-schedules";
import { refreshSchedules, schedulesReadSince, useSchedules } from "../lib/chat-schedules-api";
import { useEngineSchedules } from "../lib/engine-schedules";

import { EngineTaskList } from "./engine-schedules/EngineTaskList";
import { ScheduleItem } from "./ScheduleItem";

// The least height of one schedule in the list.
const ROW_PX = 180;

/** The bones of the list: as many schedules as it last showed. */
function ScheduleListBone({ rows, source }: { rows: number; source: ApiSource }) {
  if (rows === 0) {
    return (
      <p className="py-6 text-center text-sm">
        <TextBone>{msg("chat_schedule.empty")}</TextBone>
      </p>
    );
  }
  return (
    <div className="max-h-[60vh] divide-y divide-border/60 overflow-hidden">
      {Array.from({ length: rows }, (_, row) => (
        <div key={row} className="space-y-1.5 py-3 pe-1">
          <div className="flex items-center gap-2">
            <IconBone />
            <span className="text-sm font-medium">
              <Skeleton width="10rem" />
            </span>
          </div>
          <p className="text-xs">
            <Skeleton width="80%" />
          </p>
          <ScheduleStateBone label={msg("continuous_tab.status.active")} runNow />
          <dl>
            <SettingRowBone compact label={msg("sidebar.filter.automation")} />
          </dl>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <ActionBone label={msg("continuous_tab.delete")} />
            <ActionBone size="xs" label={msg("chat_schedule.open_chat")} />
          </div>
          {source === "local" && isLocalMode() && (
            <p className="text-xs">
              <TextBone>{msg("chat_schedule.app_open")}</TextBone>
            </p>
          )}
        </div>
      ))}
    </div>
  );
}

/** Every loop and scheduled chat of the user on one side, active first. */
function ScheduleList({
  source,
  below = false,
  onOpenChat,
}: {
  source: ApiSource;
  /** Under the engine's tasks: that list scrolls, and an empty list here says nothing. */
  below?: boolean;
  onOpenChat: (conversationId: string) => void;
}) {
  // Another view of the schedules can start the read before this list opens.
  const [startedAt, setStartedAt] = React.useState(() => schedulesReadSince(source));
  const { schedules, failed } = useSchedules(source);
  const [retrying, setRetrying] = React.useState(false);
  const hintKey = `schedules:${source}`;
  const rows = useSkeletonRows(hintKey, ROW_PX, 2);
  useRememberedCount(hintKey, schedules?.length ?? null);
  const loading = schedules === null && (!failed || retrying);
  const wait = useWait({ key: hintKey, active: loading, startedAt, failed });
  if (schedules === null) {
    return !loading ? (
      <ScheduleLoadError
        text={msg("chat_schedule.load_failed")}
        onRetry={() => {
          setStartedAt(null);
          setRetrying(true);
          void refreshSchedules(source).finally(() => setRetrying(false));
        }}
      />
    ) : (
      <div className="relative">
        <SkeletonStatus>
          <ScheduleListBone rows={rows} source={source} />
        </SkeletonStatus>
        <WaitProgress floating wait={wait} label={msg("share.loading")} />
      </div>
    );
  }
  if (schedules.length === 0) {
    return below ? null : (
      <p className="py-6 text-center text-sm text-muted-foreground">{msg("chat_schedule.empty")}</p>
    );
  }
  return (
    <RowList
      className={cn("divide-y divide-border/60", !below && "max-h-[60vh] overflow-y-auto edge-fade-y")}
    >
      {sortSchedules(schedules).map((schedule) => (
        <RemovableRow key={schedule.id} className="py-3 pe-1">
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
        </RemovableRow>
      ))}
    </RowList>
  );
}

/** The engine's tasks on this Mac, then the schedules that Skynet runs itself. */
function Schedules({
  source,
  onOpenChat,
}: {
  source: ApiSource;
  onOpenChat: (conversationId: string) => void;
}) {
  const engine = useEngineSchedules(source);
  if (engine.state === "none") return <ScheduleList source={source} onOpenChat={onOpenChat} />;
  return (
    <div className="max-h-[60vh] space-y-3 overflow-y-auto edge-fade-y">
      <EngineTaskList schedules={engine} onOpenChat={(id) => onOpenChat(sourceKey(source, id))} />
      <ScheduleList below source={source} onOpenChat={onOpenChat} />
    </div>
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
        <Schedules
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
