/** The computer whose scheduled tasks a view shows: this one, or one that is linked to it. */
import * as React from "react";

import { linkedProblemText } from "@/features/computer-links/linked-chats";
import { engineCall } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";
import { pairedMay } from "@/shared/lib/paired-may";

export interface ScheduleComputer {
  readonly environmentId: string;
  readonly name: string;
}

/** Null: this computer. */
export const ScheduleComputerContext = React.createContext<ScheduleComputer | null>(null);

/** The engine's schedule methods on the computer of this view, whether this browser may call them, and why one failed in words. */
export function useScheduleCalls() {
  const computer = React.useContext(ScheduleComputerContext);
  const environmentId = computer?.environmentId;
  return React.useMemo(
    () => ({
      call: <T,>(method: string, ...args: unknown[]): Promise<T> =>
        environmentId === undefined
          ? engineCall<T>("schedules", method, ...args)
          : engineCall<T>("linkedSchedules", method, environmentId, ...args),
      may: (method: string): boolean =>
        pairedMay(`POST /local/engine/v1/${environmentId === undefined ? "schedules" : "linkedSchedules"}/${method}`),
      // The engine's own words of a failure stay out of the view.
      failure: (error: unknown, here = msg("chat_schedule.action_failed")): string =>
        environmentId === undefined ? here : linkedProblemText(error),
    }),
    [environmentId],
  );
}
