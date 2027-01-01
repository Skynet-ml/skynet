import type { Ranking, WrappedReport } from "../types";

export type SlideId =
  | "start"
  | "families"
  | "models"
  | "spend"
  | "all_tools"
  | "computers"
  | "launches"
  | "handoffs"
  | "hours"
  | "pace"
  | "ranking"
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

/** The model families in the order that settles a tie. */
export const FAMILIES = [
  "claude",
  "codex",
  "gemini",
  "cursor",
  "opencode",
  "kiro",
  "muse",
  "pi",
  "fx",
  "other",
] as const;
export type Family = (typeof FAMILIES)[number];

type Families = NonNullable<WrappedReport["families"]>;

/** The families with enough prompts in some part of the year to need a name. */
export const shownFamilies = (families: Families): Family[] =>
  FAMILIES.filter((family) => families.some(({ shares }) => (shares?.[family] ?? 0) >= 0.01));

/** Which family led, from most to fewest parts of the year, and how often the lead changed. */
export function familyStory(families: Families): { leaders: Family[]; switches: number } | null {
  const led = families.flatMap(({ shares }) =>
    shares ? [FAMILIES.reduce((a, b) => ((shares[b] ?? 0) > (shares[a] ?? 0) ? b : a))] : [],
  );
  if (led.length === 0 || led.includes("other")) return null;
  const times = (family: Family) => led.filter((entry) => entry === family).length;
  return {
    leaders: FAMILIES.filter((family) => times(family) > 0).sort((a, b) => times(b) - times(a)),
    switches: led.filter((family, i) => i > 0 && family !== led[i - 1]).length,
  };
}

/** The best place that no other slide shows. The title slide has the first one. */
export const bestRanking = (report: WrappedReport): Ranking | undefined =>
  report.rankings?.slice(1).find(({ stat }) => stat !== "agents");

/** The slides that this year has enough history for, in order. */
export function slidesOf(report: WrappedReport): SlideId[] {
  const shown: Array<[SlideId, boolean]> = [
    ["start", true],
    ["families", familyStory(report.families ?? []) !== null],
    ["models", Boolean(report.mainModels?.length)],
    ["spend", Boolean(report.spend)],
    ["all_tools", Boolean(report.allTools)],
    ["computers", Boolean(report.byComputer)],
    ["launches", Boolean(report.launches?.length)],
    ["handoffs", Boolean(report.handoffs?.length)],
    ["hours", Boolean(report.hours)],
    ["pace", monthlyPace(report.daily).length > 1],
    ["ranking", bestRanking(report) !== undefined],
    // The two slides below already tell how many agents worked together, but not a place.
    [
      "agents",
      report.peakAgents >= 2 &&
        ((!report.away && !report.workday) ||
          Boolean(report.rankings?.slice(1).some(({ stat }) => stat === "agents"))),
    ],
    ["away", Boolean(report.away)],
    ["longest", Boolean(report.longestChat)],
    ["workday", Boolean(report.workday)],
    ["title", true],
    ["finale", true],
  ];
  return shown.filter(([, has]) => has).map(([id]) => id);
}
