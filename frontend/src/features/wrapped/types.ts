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
  /** For how many days each model was the most used one, most first. */
  mainModels?: Array<Named & { days: number }>;
  /** API-price cost of the work. */
  spend?: {
    since: string;
    totalUsd: number;
    models: Array<Named & { usd: number }>;
    restUsd: number;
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
  title: WrappedTitle;
}
