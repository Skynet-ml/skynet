/** What decides the words and the controls of a scheduled chat or a scheduled optimization. */
export interface ScheduleFacts<Reason extends string> {
  kind: "interval" | "calendar" | "self_paced" | "once" | "optimization";
  status: "active" | "paused" | "waiting" | "ended";
  /** Why it waits, paused or ended. */
  reason: Reason | null;
  /** A run or a check goes on now. */
  running: boolean;
  /** A run waits for its turn, or a check for its review: a second one cannot start. */
  waits: boolean;
  /** The day a loop ends. */
  endsAt?: string | null;
}

export interface ScheduleShows<Reason extends string> {
  label: "running" | "active" | "paused" | "ended" | "completed" | "waiting" | "not_started";
  /** It runs or will run by itself. */
  live: boolean;
  /** The reason to explain; null when there is none or the label says it all. */
  why: Reason | "expired" | null;
  /** The next time counts. */
  next: boolean;
  /** Run now can start a run. */
  runNow: boolean;
  /** The switch; null when the server refuses Resume for good. */
  toggle: "on" | "off" | null;
  edit: boolean;
}

/** A plan that ended for another reason never started: its first run did not succeed. */
const STARTED: ReadonlySet<string | null> = new Set([
  "completed",
  "missed",
  "check_failed",
  "allowance",
  "funds",
]);

/**
 * The one place that says what a schedule shows in a state, for both kinds.
 * It offers only what the server accepts, and a run that goes on hides why the
 * schedule paused or ended: that text would contradict the run.
 */
export function scheduleShows<Reason extends string>(
  { kind, status, reason, running, waits, endsAt }: ScheduleFacts<Reason>,
  now = Date.now(),
): ScheduleShows<Reason> {
  if (
    status === "waiting" ||
    (kind === "optimization" && status === "ended" && !STARTED.has(reason))
  ) {
    return {
      label: status === "waiting" ? "waiting" : "not_started",
      live: false,
      why: null,
      next: false,
      runNow: false,
      toggle: null,
      edit: false,
    };
  }
  const active = status === "active";
  const completed = status === "ended" && (reason === "done" || reason === "completed");
  // A loop that the user paused or stopped keeps that reason also after its last day.
  const expired =
    !active && (reason === "expired" || (endsAt != null && new Date(endsAt).getTime() <= now));
  return {
    label: running ? "running" : completed ? "completed" : expired ? "ended" : status,
    live: running || active,
    why: running || completed ? null : expired ? "expired" : reason,
    next: active && !running,
    runNow: !running && !waits,
    toggle: active ? "on" : completed || expired ? null : "off",
    edit:
      kind === "once" || kind === "optimization" || (kind !== "self_paced" && status !== "ended"),
  };
}
