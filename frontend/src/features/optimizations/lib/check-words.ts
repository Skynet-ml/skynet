import { formatMsg, msg } from "@/shared/lib/messages";
import type { ScheduleWords } from "@/shared/ui/schedule/schedule-editor";

/** What the shared schedule editor says for a scheduled optimization: each run is a check. */
export function checkWords(): ScheduleWords {
  return {
    label: msg("continuous_tab.schedule.label"),
    none: msg("continuous_tab.schedule.calendar.no_check"),
    count: (count) => formatMsg("continuous_tab.schedule.calendar.checks", { count }),
  };
}
