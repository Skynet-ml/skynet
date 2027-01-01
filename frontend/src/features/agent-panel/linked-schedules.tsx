"use client";

import * as React from "react";

import { EngineTaskList } from "./components/engine-schedules/EngineTaskList";
import { useLinkedSchedules } from "./lib/engine-schedules";
import { ScheduleComputerContext, type ScheduleComputer } from "./lib/schedule-computer";

/** The scheduled tasks of a linked computer, on the same screens as those of this one. */
export default function LinkedSchedules({
  environmentId,
  name,
  onOpenChat,
}: ScheduleComputer & { onOpenChat: (chatId: string) => void }) {
  const computer = React.useMemo(() => ({ environmentId, name }), [environmentId, name]);
  const { schedules, problem, retry } = useLinkedSchedules(environmentId);
  return (
    <ScheduleComputerContext.Provider value={computer}>
      <EngineTaskList schedules={schedules} problem={problem} onRetry={retry} onOpenChat={onOpenChat} />
    </ScheduleComputerContext.Provider>
  );
}
