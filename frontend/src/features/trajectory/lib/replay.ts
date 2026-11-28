/*
 * Logic of the replay player (SKY-726). The server pages one agent's steps
 * oldest first; the player loads them all in the background, so the timeline
 * and autoplay can move over every step without a wait.
 */

import type { ReplayStep } from "@/shared/lib/api";
import type { ApiSource } from "@/shared/lib/api-route";

/** Steps the player asks for in one page; the server's maximum. */
export const REPLAY_PAGE_SIZE = 50;

/** Loading stops after this many steps, so a very long run cannot fill the memory. */
export const REPLAY_LOAD_MAX = 2000;

/** What a step did, for its icon, title and detail. */
export type StepCategory = "command" | "model" | "call";

// A scorer call can land a little after the candidate event that reports it.
const WINDOW_SLACK_MS = 2000;

/** Whether a response is stale: a later load started after its request. */
export function isStaleRequest(request: number, latest: number): boolean {
  return request !== latest;
}

/** A tree id short enough to read; the full id stays in the title. */
export function shortTreeId(treeId: string): string {
  return treeId.slice(0, 12);
}

/** Sort a step into what it did. */
export function stepCategory(step: Pick<ReplayStep, "kind" | "call">): StepCategory {
  if (step.kind === "model") return "model";
  if (step.call) return "call";
  return "command";
}

/** The first line of a text with content, cut to `max` characters. */
export function firstLine(text: string | null, max = 90): string {
  const line = (text ?? "").split("\n").find((part) => part.trim() !== "")?.trim() ?? "";
  return line.length > max ? `${line.slice(0, max - 1)}…` : line;
}

/** One candidate of the replay: the agent's work on it. */
export interface ReplayCandidate {
  /** The agent steps that made the candidate, as [start, end) indices; null when there were none. */
  work: { start: number; end: number } | null;
}

/**
 * Split the steps into candidates. The scorer is not the agent, so an
 * evaluation closes a candidate: the agent steps before it are the work that
 * made it. An evaluation with no work before it (the seed) stands alone.
 *
 * Returns:
 *   The candidates in step order.
 */
export function replayCandidates(steps: ReadonlyArray<Pick<ReplayStep, "kind" | "call">>): ReplayCandidate[] {
  const candidates: ReplayCandidate[] = [];
  let open: ReplayCandidate | null = null;
  steps.forEach((step, i) => {
    if (step.call === "evaluate") {
      candidates.push(open ?? { work: null });
      open = null;
    } else if (open === null) open = { work: { start: i, end: i + 1 } };
    else open.work = { start: open.work!.start, end: i + 1 };
  });
  if (open !== null) candidates.push(open);
  return candidates;
}

/**
 * The tree a step's file changes compare against: the tree of the last
 * earlier work step, when it differs from this step's tree. A tool call
 * (evaluate, room) records an empty tree, not the repository, so it neither
 * shows file changes nor serves as a base.
 *
 * Returns:
 *   The base tree id, or null when the step is a call, has no tree or its tree did not change.
 */
export function diffBase(steps: ReadonlyArray<Pick<ReplayStep, "tree_id" | "call">>, index: number): string | null {
  const step = steps[index];
  const head = step?.tree_id;
  if (!head || step!.call) return null;
  for (let i = index - 1; i >= 0; i--) {
    const earlier = steps[i]!;
    if (earlier.call || !earlier.tree_id) continue;
    return earlier.tree_id === head ? null : earlier.tree_id;
  }
  return null;
}

/** The step-log agent of the engine loop's root, which runs every call outside an Auto lane. */
const ROOT_AGENT = "loop";

/**
 * The agent whose steps made a candidate. Each Auto lane runs as its own
 * agent, `loop/<lane>`; the rest runs as `loop`.
 *
 * Args:
 *   agents: The run's agents, as the step page lists them.
 *   lane: The lane tag of the candidate's event; null outside Auto.
 *
 * Returns:
 *   The agent id; for a candidate without a lane whose run has no root agent,
 *   the first agent; null when the run has no matching agent.
 */
export function candidateAgent(agents: ReadonlyArray<{ agent_id: string }>, lane: string | null): string | null {
  const wanted = lane === null ? ROOT_AGENT : `${ROOT_AGENT}/${lane}`;
  if (agents.some((agent) => agent.agent_id === wanted)) return wanted;
  // A lane's steps never belong to another agent, so only a laneless candidate falls back.
  return lane === null ? (agents[0]?.agent_id ?? null) : null;
}

/**
 * Whether the viewer can open a run's step log. The steps and diff routes are
 * owner only, so a shared viewer or editor, a public share and a hosted run never ask.
 */
export function canReplay(skipNetwork: boolean, source: ApiSource | undefined, sharedTier: string | null): boolean {
  return !skipNetwork && source === "local" && sharedTier === null;
}

/**
 * Choose the drawer's start width and the storage key for its saved width.
 *
 * A file tree beside the open file needs an editor's width, so the candidate
 * file browser opens wide. Each layout keeps its own saved width.
 *
 * Args:
 *   fileBrowser: Whether the drawer shows the candidate file browser.
 *
 * Returns:
 *   The storage key and the start width in pixels.
 */
export function drawerWidthDefault(fileBrowser: boolean): { key: string; px: number } {
  return fileBrowser
    ? { key: "app.trajectory.drawer.width.files", px: 1080 }
    : { key: "app.trajectory.drawer.width", px: 520 };
}

/**
 * Whether a candidate's replay takes the place of its repository files. Only
 * the owner of a repository run sees the replay, and only a scored candidate
 * has one; every other candidate keeps its files.
 *
 * Args:
 *   isRepository: Whether the viewer owns a repository run (see canReplay).
 *   hasFiles: Whether the candidate has files to show.
 *   hasReplay: Whether the candidate has a replay window.
 */
export function replayHidesFiles(isRepository: boolean, hasFiles: boolean, hasReplay: boolean): boolean {
  return isRepository && hasFiles && hasReplay;
}

/**
 * Whether the drawer opens wide for the candidate's file browser. The owner's
 * replay takes the place of the files, so the drawer opens narrow while the
 * replay loads or shows steps, and wide when the replay has none to show.
 *
 * Args:
 *   hasRepoBrowser: Whether the run shows a repository version as a file browser.
 *   isRepository: Whether the viewer owns a repository run (see canReplay).
 *   hasFiles: Whether the candidate has files to show.
 *   replayExpected: Whether the replay shows steps or is still loading.
 */
export function opensFileBrowser(
  hasRepoBrowser: boolean,
  isRepository: boolean,
  hasFiles: boolean,
  replayExpected: boolean,
): boolean {
  return hasRepoBrowser && !replayHidesFiles(isRepository, hasFiles, replayExpected);
}

/** The steps that made and scored one candidate. */
export interface CandidateWindow {
  /** The candidate's display id. */
  label: string;
  /** The previous candidate's time; null for the first candidate. */
  after: string | null;
  /** The candidate's own time. */
  until: string;
  /** The candidate's tree, for a repository run. */
  treeId: string | null;
  /** The Auto lane that found the candidate; null outside Auto. */
  lane: string | null;
}

/**
 * The window of one candidate: from the candidate before it to its own event.
 *
 * Args:
 *   candidates: The run's candidates in the order the engine found them.
 *   candidateId: The candidate to replay.
 *   label: Its display id.
 *
 * Returns:
 *   The window, or null when the candidate is not in the list.
 */
export function candidateWindow(
  candidates: ReadonlyArray<{
    candidate_id: string;
    timestamp: string;
    prompt: Record<string, string>;
    lane?: string | null;
  }>,
  candidateId: string,
  label: string,
): CandidateWindow | null {
  const at = candidates.findIndex((candidate) => candidate.candidate_id === candidateId);
  const candidate = candidates[at];
  if (candidate === undefined) return null;
  return {
    label,
    after: candidates[at - 1]?.timestamp ?? null,
    until: candidate.timestamp,
    treeId: candidate.prompt.current_candidate ?? null,
    lane: candidate.lane ?? null,
  };
}

/**
 * Whether a step belongs to a candidate: in its time window, or on its tree
 * before the window ends. The next candidate starts on this candidate's tree,
 * so a later step on the same tree is the next candidate's work.
 */
export function inWindow(step: Pick<ReplayStep, "created_at" | "tree_id">, window: CandidateWindow): boolean {
  const at = Date.parse(step.created_at);
  if (at > Date.parse(window.until) + WINDOW_SLACK_MS) return false;
  if (window.treeId !== null && step.tree_id === window.treeId) return true;
  const after = window.after === null ? -Infinity : Date.parse(window.after);
  return at > after;
}

/**
 * The steps of a candidate's window, each with its diff base. The base comes
 * from every loaded step, so the candidate's first write compares with the
 * tree that the step before the window left.
 *
 * Args:
 *   steps: The loaded steps, oldest first.
 *   window: The candidate's window.
 *
 * Returns:
 *   The window's steps, and the diff base of each one.
 */
export function windowSteps<T extends Pick<ReplayStep, "created_at" | "tree_id" | "call">>(
  steps: readonly T[],
  window: CandidateWindow,
): { steps: T[]; bases: Array<string | null> } {
  const shown: T[] = [];
  const bases: Array<string | null> = [];
  steps.forEach((step, i) => {
    if (!inWindow(step, window)) return;
    shown.push(step);
    bases.push(diffBase(steps, i));
  });
  return { steps: shown, bases };
}

/** Whether every step of a window is loaded: a loaded step is already past its end. */
export function passedWindow(steps: ReadonlyArray<Pick<ReplayStep, "created_at">>, window: CandidateWindow): boolean {
  const last = steps[steps.length - 1];
  return last !== undefined && Date.parse(last.created_at) > Date.parse(window.until) + WINDOW_SLACK_MS;
}

/** The time from a start to a moment, as m:ss or h:mm:ss. */
export function elapsedSince(start: string, at: string): string {
  const seconds = Math.max(0, Math.floor((Date.parse(at) - Date.parse(start)) / 1000));
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = String(seconds % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

/** The replay speeds a viewer can pick, as multiples of real time. */
export const REPLAY_SPEEDS = [1, 2, 4, 8, 16] as const;
export type ReplaySpeed = (typeof REPLAY_SPEEDS)[number];

/** When a step started, and how long it ran. */
export interface StepSpan {
  /** The ISO time the step started: the end of the step before it, or the candidate's start. */
  start: string;
  /** How long the step ran, in real ms. */
  ms: number;
}

/**
 * The real time span of each step. The log records a step when it ends, so a
 * step runs from the end of the step before it to its own time.
 *
 * Args:
 *   ends: The steps' ISO times, oldest first.
 *   start: When the first step started.
 *
 * Returns:
 *   One span for each step.
 */
export function stepSpans(ends: readonly string[], start: string): StepSpan[] {
  return ends.map((end, i) => {
    const from = i === 0 ? start : ends[i - 1]!;
    const ms = Date.parse(end) - Date.parse(from);
    return { start: from, ms: Number.isFinite(ms) ? Math.max(0, ms) : 0 };
  });
}

/** How fast a replayed model message streams in, in characters each second at 1×. */
export const STREAM_CHARS_PER_SECOND = 250;

/**
 * The part of a model step spent before its text streams: the model thinks
 * first, then writes. The text ends when the step ends.
 *
 * Args:
 *   ms: The step's real time.
 *   chars: The message length.
 *
 * Returns:
 *   The real ms of thinking before the first character.
 */
export function thinkingMs(ms: number, chars: number): number {
  return Math.max(0, ms - (Math.max(0, chars) / STREAM_CHARS_PER_SECOND) * 1000);
}
