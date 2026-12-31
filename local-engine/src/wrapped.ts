/** The year summary of the chats that T3 ran. T3 reads the history and counts; this file only renames the parts. */
import type { T3Connection } from "./connection.ts";
import type { Context } from "./context.ts";
import { linkedEngines } from "./linked-engine.ts";
import {
  WRAPPED_MIN_PROMPTS,
  WRAPPED_UNTIL,
  WS_METHODS,
  buildWrappedReport,
  wrappedMachines,
  wrappedSpendSince,
  type RpcSuccess,
  type T3WrappedReport,
} from "./t3.ts";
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

const STATS = {
  agentsAtOnce: "agents",
  tasksHandedOff: "handoffs",
  agentMinutesPerPrompt: "minutes",
  busiestDay: "busiest_day",
  nightPrompts: "night",
  earlyPrompts: "early",
  weekendPrompts: "weekend",
  phonePrompts: "phone",
} as const satisfies Record<
  T3WrappedReport["rankings"][number]["stat"],
  NonNullable<WrappedReport["rankings"]>[number]["stat"]
>;

/** The story does not wait longer than T3's does for the usage of other tools, or for a linked computer. */
const USAGE_PATIENCE_MS = 8000;
const RESCAN_MS = 500;
const HOUR_MS = 3_600_000;

type History = RpcSuccess<typeof WS_METHODS.serverGetWrappedHistory>;
type Usage = RpcSuccess<typeof WS_METHODS.serverGetUsageSummary>;

/** One computer whose history was read. */
interface Machine {
  readonly connection: Pick<T3Connection, "call">;
  readonly history: History;
}

const utcDay = (at: number) => new Date(at).toISOString().slice(0, 10);

export function createWrapped(
  { connection }: Pick<Context, "connection">,
  patienceMs = USAGE_PATIENCE_MS,
  openLinked: (environmentId: string) => Promise<Pick<Machine, "connection">> = (environmentId) =>
    linkedEngines(connection).open(environmentId),
): WrappedApi {
  /** Rejects when the answer takes too long. */
  async function inTime<T>(work: Promise<T>): Promise<T> {
    let timer: NodeJS.Timeout | undefined;
    const late = new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(new Error("The linked computer did not answer in time.")), patienceMs);
    });
    try {
      return await Promise.race([work, late]);
    } finally {
      clearTimeout(timer);
    }
  }

  /** The history of each linked computer. T3 opens a session only over a link with full access. */
  async function readLinked(): Promise<{ machines: Machine[]; missing: string[] }> {
    const { links } = await connection.call(WS_METHODS.peerLinksList, {});
    const missing: string[] = [];
    const machines = await Promise.all(
      links.map(async ({ environmentId, label, access, status }): Promise<Machine[]> => {
        try {
          if (access !== "full-access" || status !== "reachable") throw new Error("The link cannot read it.");
          const read = async () => {
            const linked = await openLinked(environmentId);
            return { connection: linked.connection, history: await linked.connection.call(WS_METHODS.serverGetWrappedHistory, {}) };
          };
          return [await inTime(read())];
        } catch {
          missing.push(label);
          return [];
        }
      }),
    );
    return { machines: machines.flat(), missing };
  }

  /** Null when no complete scan came in time. T3 reads only the agents that the user allowed. */
  async function readUsage({ connection }: Machine, since: number): Promise<Usage | null> {
    let waits = true;
    let timer: NodeJS.Timeout | undefined;
    const late = new Promise<null>((done) => {
      timer = setTimeout(() => {
        waits = false;
        done(null);
      }, patienceMs);
    });
    const scan = async (): Promise<Usage | null> => {
      while (waits) {
        const usage = await connection.call(WS_METHODS.serverGetUsageSummary, {
          // T3's own spend starts and ends on UTC days, so the rest has to as well.
          sinceDay: utcDay(since) as never,
          untilDay: utcDay(Date.parse(WRAPPED_UNTIL) - 1) as never,
          timeZone: "UTC",
        });
        // Half a scan would make the share of the app look too large.
        if (!usage.sources.some(({ refreshing }) => refreshing)) return usage;
        await new Promise((done) => setTimeout(done, Math.min(RESCAN_MS, patienceMs)));
      }
      return null;
    };
    try {
      return await Promise.race([scan(), late]);
    } finally {
      waits = false;
      clearTimeout(timer);
    }
  }

  async function readSource(machine: Machine, since: number) {
    const { environment, providers, settings } = await machine.connection.call(WS_METHODS.serverGetConfig, {});
    const instances = Object.entries(settings.providerInstances);
    // The other agents keep their history on disk. T3 reads Cursor's from its server, with the account's key.
    const needsKey = instances.some(([, { driver, usageAccess }]) => driver === "cursor" && usageAccess === "allowed");
    const usage = needsKey ? null : await readUsage(machine, since).catch(() => null);
    const access = new Map(instances.map(([name, { usageAccess }]) => [name, usageAccess]));
    const enabled = new Set<string>(providers.flatMap((provider) => (provider.enabled ? [provider.instanceId] : [])));
    return {
      environmentId: environment.environmentId,
      label: environment.label,
      kind: "server" as const,
      history: machine.history,
      usage,
      hasUnreadAgents:
        [...enabled].some((instance) => access.get(instance) === "denied") ||
        (usage?.accessRequests ?? []).some(
          ({ instanceId }) => enabled.has(instanceId) && access.get(instanceId) === undefined,
        ),
    };
  }

  /** What all tools came to, or, where only the spend of this app is known, how the computers share it. */
  async function readSpend(
    machines: readonly Machine[],
    since: number,
    allRead: boolean,
  ): Promise<Pick<WrappedReport, "allTools" | "byComputer">> {
    const sum = wrappedMachines(await Promise.all(machines.map((machine) => readSource(machine, since))));
    if (sum?.countsOtherTools) return { allTools: { totalUsd: sum.usd, ownUsd: sum.t3Usd, complete: sum.isComplete && allRead } };
    if (!sum || sum.list.length < 2) return {};
    return { byComputer: sum.list.map(({ label, usd }) => ({ name: label, usd })) };
  }

  return {
    async read(timeZone) {
      const own: Machine = { connection, history: await connection.call(WS_METHODS.serverGetWrappedHistory, {}) };
      // The year of this computer does not depend on the others.
      const linked = await readLinked().catch(() => ({ machines: [], missing: [] }));
      const machines = [own, ...linked.machines];
      const histories = machines.map(({ history }) => history);
      const report = buildWrappedReport(histories, timeZone);
      const since =
        report.spend && report.prompts >= WRAPPED_MIN_PROMPTS ? wrappedSpendSince(histories) : null;
      // One slide depends on this read. The year does not.
      const spend = since === null ? {} : await readSpend(machines, since, linked.missing.length === 0).catch(() => ({}));
      return {
        ...toReport(report),
        ...spend,
        ...(machines.length + linked.missing.length > 1 && {
          computers: { read: machines.length, missing: linked.missing },
        }),
      };
    },
  };
}

/** Chat ids stay here: the summary makes a picture that people share. */
export function toReport(report: T3WrappedReport): WrappedReport {
  const { families, launches, mainModel, spend, handoffs, hours, away, longestThread, workday, rankings, startedBeforePercent } = report;
  const isCompared = rankings.length > 0 || startedBeforePercent !== undefined || spend?.topPercent !== undefined;
  return {
    year: report.year,
    prompts: report.prompts,
    chatsDone: report.settledThreads,
    daily: report.daily.map(({ day, prompts }) => ({ day, prompts })),
    ...(families && { families: families.map(({ start, shares }) => ({ start, shares })) }),
    ...(launches && {
      launches: launches.map(({ model, launchedAt, triedAt }) => ({ model: model.name, hours: (triedAt - launchedAt) / HOUR_MS })),
    }),
    ...(mainModel && { mainModels: mainModel.ranking.map(({ model, days }) => ({ model: model.name, days })) }),
    ...(spend && {
      spend: {
        since: spend.since,
        totalUsd: spend.totalUsd,
        models: spend.models.map(({ model, usd }) => ({ model: model.name, usd })),
        restUsd: spend.restUsd,
        ...(spend.recentUsd >= 1 && { recentUsd: spend.recentUsd }),
        ...(spend.topPercent !== undefined && { topPercent: spend.topPercent }),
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
    // T3 compares on this computer, with fixed numbers that come with it.
    ...(isCompared && { compared: { from: report.comparedFrom, to: report.comparedTo } }),
    ...(rankings.length > 0 && {
      rankings: rankings.map(({ stat, value, typical, topPercent }) => ({ stat: STATS[stat], value, typical, topPercent })),
    }),
    ...(startedBeforePercent !== undefined && { startedBeforePercent }),
    title: TITLES[report.title],
  };
}
