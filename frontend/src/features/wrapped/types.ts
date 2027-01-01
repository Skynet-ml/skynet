export const MIN_PROMPTS = 20;
/** The one year that the engine counts. The row needs it before the answer comes. */
export const WRAPPED_YEAR = 2026;

export type WrappedTitle =
  | "controller"
  | "manager"
  | "absent_boss"
  | "sprinter"
  | "night_shift"
  | "opening_shift"
  | "weekend_shift"
  | "remote_worker"
  | "free_agent"
  | "regular";

/** One number of the user beside the median of other people. Shares are 0 to 1. */
export interface Ranking {
  stat: "agents" | "handoffs" | "minutes" | "busiest_day" | "night" | "early" | "weekend" | "phone";
  value: number;
  typical: number;
  topPercent: number;
}

interface Named {
  /** The name of a model as the user knows it. */
  model: string;
}

/** One year of chats on the user's computers. A part is missing when there is too little for it. */
export interface WrappedReport {
  year: number;
  prompts: number;
  chatsDone: number;
  /** Prompts on each active day (`YYYY-MM-DD`), oldest first. */
  daily: Array<{ day: string; prompts: number }>;
  /** The share of each model family (0 to 1) in each part of the year. Null when a part has too few prompts. */
  families?: Array<{ start: string; shares: Record<string, number> | null }>;
  /** The computers in this year, with this one. `missing`: names of linked computers that were not read. */
  computers?: { read: number; missing: string[] };
  /** Spend on these computers in all tools, and the part that ran here. Not `complete`: more was spent than was read. */
  allTools?: { totalUsd: number; ownUsd: number; complete: boolean };
  /** Spend on each computer, most first. Only with two or more, and only where `allTools` has nothing to say. */
  byComputer?: Array<{ name: string; usd: number }>;
  /** The hours from the release of a model to the first prompt to it, quickest first. */
  launches?: Array<{ model: string; hours: number }>;
  /** For how many days each model was the most used one, most first. */
  mainModels?: Array<Named & { days: number }>;
  /** API-price cost of the work. */
  spend?: {
    since: string;
    totalUsd: number;
    models: Array<Named & { usd: number }>;
    restUsd: number;
    /** Spend in the last 30 days of the year summary. Missing when it is less than a dollar. */
    recentUsd?: number;
    /** The place of `recentUsd` among other people. Only in the top 10%. */
    topPercent?: number;
    peakDay?: { day: string; usd: number };
  };
  /** Tasks that one model handed to another, most first. */
  handoffs?: Array<{ from: string; to: string; tasks: number }>;
  hours?: {
    /** Prompts in each local hour, midnight first. */
    prompts: number[];
    quiet?: { from: number; length: number };
  };
  /** The most agents that worked at the same moment. */
  peakAgents: number;
  /** The break between two prompts in which agents worked the most. Times are in milliseconds. */
  away?: {
    start: number;
    end: number;
    agentHours: number;
    runs: Array<{ start: number; end: number }>;
  };
  longestChat?: { prompts: number; days: Array<{ day: string; prompts: number }> };
  /** The day on which agents worked more hours together than a day has. */
  workday?: { day: string; agentHours: number; chats: number[] };
  /** The days of the comparisons with other people, both included. Only with a comparison. */
  compared?: { from: string; to: string };
  /** The places in the top 10%, rarest first. */
  rankings?: Ranking[];
  /** The share of people who started later, from 0 to 100. */
  startedBeforePercent?: number;
  title: WrappedTitle;
}
