/** The year summary of the chats that T3 ran. T3 reads the history and counts; this file only renames the parts. */
import type { Context } from "./context.ts";
import { WS_METHODS, buildWrappedReport, type T3WrappedReport } from "./t3.ts";
import type { WrappedApi, WrappedReport } from "./types.ts";

const TITLES = {
  airTrafficController: "controller",
  middleManager: "manager",
  absenteeBoss: "absent_boss",
  speedrunner: "sprinter",
  nightShift: "night_shift",
  openingShift: "opening_shift",
  weekendWarrior: "weekend_shift",
  remoteWorker: "remote_worker",
  freeAgent: "free_agent",
  regular: "regular",
} as const satisfies Record<T3WrappedReport["title"], WrappedReport["title"]>;

export function createWrapped({ connection }: Pick<Context, "connection">): WrappedApi {
  return {
    async read(timeZone) {
      return toReport(buildWrappedReport([await connection.call(WS_METHODS.serverGetWrappedHistory, {})], timeZone));
    },
  };
}

/** Chat ids stay here: the summary makes a picture that people share. */
export function toReport(report: T3WrappedReport): WrappedReport {
  const { mainModel, spend, handoffs, hours, away, longestThread, workday } = report;
  return {
    year: report.year,
    prompts: report.prompts,
    chatsDone: report.settledThreads,
    daily: report.daily.map(({ day, prompts }) => ({ day, prompts })),
    ...(mainModel && { mainModels: mainModel.ranking.map(({ model, days }) => ({ model: model.name, days })) }),
    ...(spend && {
      spend: {
        since: spend.since,
        totalUsd: spend.totalUsd,
        models: spend.models.map(({ model, usd }) => ({ model: model.name, usd })),
        restUsd: spend.restUsd,
        ...(spend.peakDay && { peakDay: { day: spend.peakDay.day, usd: spend.peakDay.usd } }),
      },
    }),
    ...(handoffs && { handoffs: handoffs.map(({ from, to, tasks }) => ({ from: from.name, to: to.name, tasks })) }),
    ...(hours && {
      hours: { prompts: hours.prompts, ...(hours.quiet && { quiet: { from: hours.quiet.from, length: hours.quiet.length } }) },
    }),
    peakAgents: report.peakAgents,
    ...(away && {
      away: {
        start: away.startedAt,
        end: away.endedAt,
        agentHours: away.agentHours,
        runs: away.spans.map(({ startedAt, endedAt }) => ({ start: startedAt, end: endedAt })),
      },
    }),
    ...(longestThread && {
      longestChat: {
        prompts: longestThread.prompts,
        days: longestThread.days.map(({ day, prompts }) => ({ day, prompts })),
      },
    }),
    ...(workday && {
      workday: { day: workday.day, agentHours: workday.agentHours, chats: workday.threads.map(({ hours: spent }) => spent) },
    }),
    title: TITLES[report.title],
  };
}
