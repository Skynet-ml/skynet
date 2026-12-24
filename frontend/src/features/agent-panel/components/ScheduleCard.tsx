"use client";

import * as React from "react";

import type { AgentToolCall } from "@/shared/ui/agent/types";

import { toolSchedule, type ChatSchedule } from "../lib/chat-schedules";
import { refreshSchedules, useSchedules } from "../lib/chat-schedules-api";

import { ChatSourceContext } from "./JobSummaryCard";
import { ScheduleItem } from "./ScheduleItem";
import { ToolCallRow } from "./ToolCallRow";

function LiveSchedule({ initial }: { initial: ChatSchedule }) {
  const source = React.useContext(ChatSourceContext);
  const { schedules, failed } = useSchedules(source);
  const known = schedules?.find((s) => s.id === initial.id);
  // A read from before the agent's call does not hold the new schedule. Only a
  // read that starts after this card shows can say that the schedule is gone.
  const [checked, setChecked] = React.useState(false);
  React.useEffect(() => {
    let gone = false;
    void refreshSchedules(source).then(() => {
      if (!gone) setChecked(true);
    });
    return () => {
      gone = true;
    };
  }, [source, initial.id]);
  return (
    <div className="w-full rounded-xl border border-border bg-card px-3 py-2">
      <ScheduleItem
        schedule={known ?? initial}
        source={source}
        deleted={!known && checked && !failed && schedules !== null}
      />
    </div>
  );
}

/**
 * The chat card of a loop or a scheduled chat that the agent set up: what it
 * does, how often, its next run and its last runs, live, with its switch and Delete.
 * A refusal or an error shows the plain step row.
 */
export function ScheduleCard({ call }: { call: AgentToolCall }) {
  const schedule =
    call.status === "done" ? toolSchedule((call.payload ?? {}).result) : null;
  return (
    <>
      <ToolCallRow call={call} />
      {schedule && <LiveSchedule key={schedule.id} initial={schedule} />}
    </>
  );
}
