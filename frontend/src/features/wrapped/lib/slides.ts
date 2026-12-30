import type { WrappedReport } from "../types";

export type SlideId =
  | "start"
  | "models"
  | "spend"
  | "handoffs"
  | "hours"
  | "pace"
  | "agents"
  | "away"
  | "longest"
  | "workday"
  | "title"
  | "finale";

/** Average prompts on an active day, for each month with prompts. */
export function monthlyPace(
  daily: WrappedReport["daily"],
): Array<{ month: string; prompts: number }> {
  const months = new Map<string, { days: number; prompts: number }>();
  for (const { day, prompts } of daily) {
    const month = day.slice(0, 7);
    const sum = months.get(month) ?? { days: 0, prompts: 0 };
    months.set(month, { days: sum.days + 1, prompts: sum.prompts + prompts });
  }
  return [...months].map(([month, sum]) => ({
    month,
    prompts: Math.round(sum.prompts / sum.days),
  }));
}

/** The slides that this year has enough history for, in order. */
export function slidesOf(report: WrappedReport): SlideId[] {
  const shown: Array<[SlideId, boolean]> = [
    ["start", true],
    ["models", Boolean(report.mainModels?.length)],
    ["spend", Boolean(report.spend)],
    ["handoffs", Boolean(report.handoffs?.length)],
    ["hours", Boolean(report.hours)],
    ["pace", monthlyPace(report.daily).length > 1],
    // The two slides below already tell how many agents worked together.
    ["agents", report.peakAgents >= 2 && !report.away && !report.workday],
    ["away", Boolean(report.away)],
    ["longest", Boolean(report.longestChat)],
    ["workday", Boolean(report.workday)],
    ["title", true],
    ["finale", true],
  ];
  return shown.filter(([, has]) => has).map(([id]) => id);
}
