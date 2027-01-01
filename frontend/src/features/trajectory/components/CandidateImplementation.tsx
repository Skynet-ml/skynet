"use client";

import { memo, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { motion, useReducedMotion } from "motion/react";
import { IconSwap } from "@/shared/ui/icon-swap";
import { Brain, CaretLeft, CaretRight, GitDiff, Pause, Play, Terminal, Wrench } from "@/shared/ui/icons";
import { getReplaySteps, type ReplayStep, type ReplayTreeDiff } from "@/shared/lib/api";
import type { ApiSource } from "@/shared/lib/api-route";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { formatMsg, msg } from "@/shared/lib/messages";
import { AgentThread } from "@/shared/ui/agent";
import { StepRow } from "@/shared/ui/agent/activity-steps";
import { MessageMarkdown } from "@/shared/ui/agent/message-markdown";
import { ReplyLoop } from "@/shared/ui/agent/reply-loop";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Skeleton } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useWait } from "@/shared/hooks/use-wait";
import { HIGHLIGHT_TRANSITION } from "@/shared/ui/motion";
import { HoverTooltip } from "@/shared/ui/tooltip-button";
import { cn } from "@/shared/lib/utils";
import {
  REPLAY_LOAD_MAX,
  REPLAY_PAGE_SIZE,
  REPLAY_SPEEDS,
  candidateAgent,
  elapsedSince,
  firstLine,
  isStaleRequest,
  passedWindow,
  replayCandidates,
  stepCategory,
  stepSpans,
  thinkingMs,
  windowSteps,
  type CandidateWindow,
  type ReplaySpeed,
  type StepCategory,
} from "../lib/replay";
import { ReplayStepDetail } from "./ReplayStepDetail";

const EASE_OUT = [0.16, 1, 0.3, 1] as const;

const CATEGORY_ICON: Record<StepCategory, typeof Terminal> = {
  command: Terminal,
  model: Brain,
  call: Wrench,
};

const NO_LINKS = () => false;
const PROSE_CLASS = "text-sm leading-relaxed text-foreground";

/** The target a step's row shows after its kind: the command line or the tool's name. */
function stepTarget(step: ReplayStep, category: StepCategory): string {
  if (category === "command") return firstLine(step.command);
  return step.call ?? "";
}

/** The whole seconds of a live clock, as the chat's thinking line writes them. */
function seconds(ms: number): string {
  return `${Math.floor(ms / 1000)}${msg("shared.agent.seconds_short")}`;
}

/**
 * One step of a candidate's work, drawn as the agent chat draws a turn: model
 * reasoning as plain prose, and every other step as one quiet line that
 * opens to what the step did.
 */
function ThreadStep({
  step,
  base,
  optimizationId,
  source,
  diffCache,
}: {
  step: ReplayStep;
  /** The tree the step's file changes compare against (see diffBase). */
  base: string | null;
  optimizationId: string;
  source?: ApiSource;
  diffCache: Map<string, ReplayTreeDiff>;
}) {
  const category = stepCategory(step);
  const detail = (shown: ReplayStep) => (
    <ReplayStepDetail step={shown} base={base} optimizationId={optimizationId} source={source} diffCache={diffCache} />
  );

  if (category === "model" && step.response != null) {
    const files = base !== null && step.tree_id !== null;
    return (
      <div className="flex min-w-0 flex-col gap-2">
        {/* Links stay text: a run's model can write any URL. */}
        <MessageMarkdown content={step.response} allowLink={NO_LINKS} className={PROSE_CLASS} />
        {(files || step.truncated) && (
          <StepRow icon={GitDiff} label={msg("replay.files.title")} status="done">
            {detail({ ...step, response: null })}
          </StepRow>
        )}
      </div>
    );
  }

  const empty = step.command == null && step.output == null && step.response == null;
  const hasBody = !empty || base !== null || step.truncated;
  const failed = category === "command" && step.exit_code != null && step.exit_code !== 0;
  const target = stepTarget(step, category);
  return (
    <StepRow
      icon={CATEGORY_ICON[category]}
      label={msg(`replay.kind.${category}`)}
      detail={
        target && (
          <code className="font-mono" dir="ltr" title={target}>
            {target}
          </code>
        )
      }
      status={failed ? "error" : "done"}
      errorLabel={failed ? formatMsg("replay.exit_code", { code: String(step.exit_code) }) : undefined}
    >
      {hasBody && detail(step)}
    </StepRow>
  );
}

/**
 * The step the replay is inside now, drawn as the chat draws a live turn.
 *
 * Model prose first thinks, with the reply loop and a seconds clock, then
 * streams its text so that the last character lands when the step ended.
 * Every other step is a running row with its own clock.
 *
 * Args:
 *   step: The live step.
 *   elapsed: The real ms of the step played so far.
 *   ms: The step's real time.
 *   active: Whether the replay plays; a paused step keeps its place.
 */
function LiveStep({ step, elapsed, ms, active }: { step: ReplayStep; elapsed: number; ms: number; active: boolean }) {
  const category = stepCategory(step);
  if (category === "model" && step.response != null) {
    const text = step.response;
    const think = thinkingMs(ms, text.length);
    if (elapsed < think || text.length === 0) {
      return (
        <div
          role="status"
          className="flex min-w-0 items-center gap-2 py-0.5 text-[0.8125rem] leading-5 text-muted-foreground"
        >
          {active && (
            <span className="relative size-4 shrink-0" aria-hidden="true">
              <ReplyLoop className="absolute inset-0 text-primary" />
            </span>
          )}
          <span className={cn("select-none", active && "agent-shimmer-text")}>{msg("shared.agent.thinking")}</span>
          <span className="font-mono text-[0.6875rem] tabular-nums text-muted-foreground/70" dir="ltr">
            {seconds(elapsed)}
          </span>
        </div>
      );
    }
    const part = ms - think > 0 ? (elapsed - think) / (ms - think) : 1;
    return (
      <MessageMarkdown
        content={text.slice(0, Math.ceil(Math.min(1, part) * text.length))}
        allowLink={NO_LINKS}
        className={PROSE_CLASS}
      />
    );
  }
  const target = stepTarget(step, category);
  return (
    <StepRow
      icon={CATEGORY_ICON[category]}
      label={msg(`replay.kind.${category}`)}
      detail={
        target && (
          <code className="font-mono" dir="ltr" title={target}>
            {target}
          </code>
        )
      }
      status={active ? "running" : "done"}
      marks={
        <span className="shrink-0 font-mono text-[0.625rem] tabular-nums text-muted-foreground/70" dir="ltr">
          {seconds(elapsed)}
        </span>
      }
    />
  );
}

/**
 * One row of the replay log: the time the step started, from the candidate's
 * start, and the step. Memoized, so the live clock re-renders only the live row.
 */
const StepItem = memo(function StepItem({
  step,
  base,
  optimizationId,
  source,
  diffCache,
  gutter,
  enter,
  live,
  elapsed,
  ms,
  active,
}: {
  step: ReplayStep;
  base: string | null;
  optimizationId: string;
  source?: ApiSource;
  diffCache: Map<string, ReplayTreeDiff>;
  /** The step's start, as time since the candidate started. */
  gutter: string;
  /** Whether the row slides in when it mounts. */
  enter: boolean;
  live: boolean;
  elapsed: number;
  ms: number;
  active: boolean;
}) {
  const reduce = useReducedMotion();
  return (
    <motion.div
      initial={enter && !reduce ? { opacity: 0, y: 6 } : false}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.22, ease: EASE_OUT }}
      className="flex min-w-0 gap-2"
    >
      <span
        title={msg("replay.elapsed")}
        className="w-10 shrink-0 text-end font-mono text-[0.6875rem] leading-5 tabular-nums text-muted-foreground/70"
        dir="ltr"
      >
        +{gutter}
      </span>
      <div className="min-w-0 flex-1">
        {live ? (
          <LiveStep step={step} elapsed={elapsed} ms={ms} active={active} />
        ) : (
          <ThreadStep
            step={step}
            base={base}
            optimizationId={optimizationId}
            source={source}
            diffCache={diffCache}
          />
        )}
      </div>
    </motion.div>
  );
});

// The run page's tab style: the same row, type and colours, so a candidate's
// two panels switch the way the run's own tabs do.
export const CANDIDATE_TAB_CLASS =
  "relative min-h-9 shrink-0 flex-none rounded-none border-b-2 border-transparent px-2.5 py-2 text-xs text-foreground/70 transition-all duration-200 hover:text-foreground data-[state=active]:border-transparent data-[state=active]:bg-transparent data-[state=active]:font-medium data-[state=active]:text-primary data-[state=active]:shadow-none sm:px-3.5";

/** The run tabs' underline: one per tab row, so it slides from the old tab to the new one. */
export function TabUnderline({ layoutId }: { layoutId: string }) {
  const reduce = useReducedMotion();
  return (
    <motion.span
      layoutId={layoutId}
      transition={reduce ? { duration: 0 } : HIGHLIGHT_TRANSITION}
      className="pointer-events-none absolute inset-x-0 -bottom-0.5 h-0.5 bg-primary"
      aria-hidden="true"
    />
  );
}

/**
 * The loaded steps of the candidate's agent, read in pages from the
 * candidate's start until its window ends. `capped` says the load stopped at
 * REPLAY_LOAD_MAX before the window ended. No window loads nothing.
 */
function useReplaySteps(optimizationId: string, source: ApiSource | undefined, window: CandidateWindow | null) {
  const [steps, setSteps] = useState<ReplayStep[]>([]);
  const [loading, setLoading] = useState(window !== null);
  const [failed, setFailed] = useState(false);
  const [capped, setCapped] = useState(false);
  // The window whose load ended; a new window is pending until its own load ends.
  const [doneFor, setDoneFor] = useState<CandidateWindow | null>(null);
  // Each load takes a new number; pages of a load that is no longer the latest are dropped.
  const latestRequest = useRef(0);

  useEffect(() => {
    const request = ++latestRequest.current;
    if (window === null) {
      setSteps([]);
      setLoading(false);
      setFailed(false);
      setCapped(false);
      return;
    }
    // The server starts the pages a few steps before the candidate's start,
    // so a late candidate in a long run loads only its own window.
    const since = window.after ?? undefined;
    // A new window, a drawer close (which passes no window) or an unmount cancels the load,
    // so it fetches no more pages.
    let cancelled = false;
    let loaded: ReplayStep[] = [];
    const stale = () => cancelled || isStaleRequest(request, latestRequest.current);
    const load = async () => {
      setLoading(true);
      setFailed(false);
      setCapped(false);
      setSteps([]);
      try {
        // The first page names the run's agents; no agent id pages the first one by id.
        let next = await getReplaySteps(optimizationId, { since, limit: REPLAY_PAGE_SIZE }, source);
        if (stale()) return;
        const agentId = candidateAgent(next.agents, window.lane);
        if (agentId === null) return;
        if (agentId !== next.agent_id) {
          next = await getReplaySteps(optimizationId, { agentId, since, limit: REPLAY_PAGE_SIZE }, source);
          if (stale()) return;
        }
        for (;;) {
          loaded = [...loaded, ...next.steps];
          setSteps(loaded);
          if (!next.has_more || next.steps.length === 0 || passedWindow(loaded, window)) break;
          if (loaded.length >= REPLAY_LOAD_MAX) {
            setCapped(true);
            break;
          }
          if (stale()) return;
          next = await getReplaySteps(
            optimizationId,
            { agentId, afterSeq: next.next_after_seq, limit: REPLAY_PAGE_SIZE },
            source,
          );
          if (stale()) return;
        }
      } catch {
        if (!stale()) setFailed(true);
      } finally {
        if (!stale()) {
          setLoading(false);
          setDoneFor(window);
        }
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [optimizationId, source, window]);

  return { steps, loading, failed, capped, settled: window !== null && doneFor === window };
}

/** The loaded replay of one candidate: its steps, the step indexes of its work, and the load state. */
export type CandidateReplay = ReturnType<typeof useCandidateReplay>;

/**
 * Load the agent work of one candidate. The drawer loads it, so it knows
 * whether the replay has steps to show before the Implementation tab opens.
 *
 * Args:
 *   optimizationId: The run whose step log holds the work.
 *   source: The API side that serves the run.
 *   window: The candidate's place in the step log; null loads nothing.
 *
 * Returns:
 *   The window, its steps and diff bases, the work indexes, the load state,
 *   `shows` (true when the full load found steps to show) and `pending`
 *   (true until the load of the current window ends).
 */
export function useCandidateReplay(
  optimizationId: string | undefined,
  source: ApiSource | undefined,
  window: CandidateWindow | null,
) {
  // The panel builds a new window on each poll that brings new candidates.
  // Keyed on its values, a poll neither reloads the steps nor stops the replay.
  const loads = window !== null && optimizationId !== undefined;
  const label = window?.label ?? "";
  const after = window?.after ?? null;
  const until = window?.until ?? "";
  const treeId = window?.treeId ?? null;
  const lane = window?.lane ?? null;
  const stableWindow = useMemo<CandidateWindow | null>(
    () => (loads ? { label, after, until, treeId, lane } : null),
    [loads, label, after, until, treeId, lane],
  );
  const {
    steps: loaded,
    loading,
    failed,
    capped,
    settled,
  } = useReplaySteps(optimizationId ?? "", source, stableWindow);
  const { steps, bases } = useMemo(
    () => (stableWindow === null ? { steps: [], bases: [] } : windowSteps(loaded, stableWindow)),
    [loaded, stableWindow],
  );
  const work = useMemo(
    () =>
      replayCandidates(steps).flatMap((candidate) =>
        candidate.work === null
          ? []
          : Array.from({ length: candidate.work.end - candidate.work.start }, (_, i) => candidate.work!.start + i),
      ),
    [steps],
  );
  const shows = work.length > 0 && settled && !failed && !capped;
  // True from the first render of a new window, before its load starts, so the drawer width does not jump.
  const pending = stableWindow !== null && !settled;
  // One object for one state, so the drawer can tell when the replay changed.
  return useMemo(
    () => ({ window: stableWindow, steps, bases, work, loading, failed, capped, shows, pending }),
    [stableWindow, steps, bases, work, loading, failed, capped, shows, pending],
  );
}

const TRANSPORT_BUTTON =
  "group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 flex size-7 shrink-0 cursor-pointer items-center justify-center rounded-soft text-muted-foreground transition-colors duration-150 ease-out hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-40 motion-reduce:transition-none";

const STEPS_LAYOUT_KEY = "replay-steps";
const STEP_WIDTHS = ["58%", "42%", "66%", "50%"];

/** The bones of closed step rows: the start time, the kind's icon and one line. */
function StepBones({ rows }: { rows: number }) {
  return (
    <div className="flex flex-col gap-3">
      {Array.from({ length: rows }, (_, row) => (
        <div key={row} className="flex min-w-0 gap-2">
          <div className="flex h-5 w-10 shrink-0 items-center justify-end">
            <Skeleton width={28} height={10} containerClassName="leading-none" />
          </div>
          <div className="flex min-w-0 flex-1 items-center gap-2 py-0.5 text-[0.8125rem] leading-5 any-pointer-coarse:min-h-[44px]">
            <Skeleton width={14} height={14} containerClassName="shrink-0 leading-none" />
            <Skeleton
              width={STEP_WIDTHS[row % STEP_WIDTHS.length]}
              containerClassName="min-w-0 flex-1"
            />
          </div>
        </div>
      ))}
    </div>
  );
}

/** The player and the first steps while a candidate's replay loads. */
function ReplaySkeleton() {
  const rows = useSkeletonRows(STEPS_LAYOUT_KEY, 36, 6);
  return (
    <SkeletonStatus label={msg("replay.loading")} className="min-h-0 flex-1 overflow-hidden">
      <div className="flex items-center gap-1 border-b border-border/50 px-3 py-1.5">
        {[0, 1, 2].map((button) => (
          <div
            key={button}
            className="flex size-7 shrink-0 items-center justify-center any-pointer-coarse:size-[44px]"
          >
            <Skeleton width={16} height={16} containerClassName="flex leading-none" />
          </div>
        ))}
        <Skeleton height={4} containerClassName="mx-1.5 flex min-w-0 flex-1 leading-none" />
        <Skeleton width={52} height={10} containerClassName="shrink-0 leading-none" />
        <div className="flex h-7 min-w-9 shrink-0 items-center justify-center any-pointer-coarse:h-[44px] any-pointer-coarse:min-w-[44px]">
          <Skeleton width={16} height={10} containerClassName="flex leading-none" />
        </div>
      </div>
      <div className="px-4 py-4">
        <div className="-mt-1 pb-2">
          <StepBones rows={rows} />
        </div>
      </div>
    </SkeletonStatus>
  );
}

/**
 * The agent work that made one candidate: its steps in the chat's step style,
 * with a player that replays them as the live agent ran them.
 *
 * All steps show at first. Play runs them again at their real pace (times the
 * speed): each step runs live for as long as it ran, model prose thinks and
 * then streams, and the view follows the newest line until the user scrolls
 * up. Each step shows its start time since the candidate started.
 *
 * Args:
 *   optimizationId: The run whose step log holds the work.
 *   source: The API side that serves the run.
 *   replay: The candidate's loaded replay, from useCandidateReplay.
 */
export function CandidateImplementation({
  optimizationId,
  source,
  replay,
}: {
  optimizationId: string;
  source?: ApiSource;
  replay: CandidateReplay;
}) {
  const { steps, bases, work, loading, failed, capped } = replay;
  const span = replay.window;
  const wait = useWait({
    key: "replay-steps",
    active: loading,
    subject: span ? `${span.label}:${span.after}:${span.until}` : null,
    failed,
  });
  // The server gives no total, so the count of loaded steps is the real progress.
  const waitLabel =
    steps.length > 0
      ? formatMsg("replay.loading_count", { count: steps.length })
      : msg("replay.loading");
  const after = replay.window?.after ?? null;
  const [diffCache] = useState(() => new Map<string, ReplayTreeDiff>());
  // The backend writes a step when it ends, so a step runs from the end of the
  // step before it; the first one runs from the candidate's start.
  const first = work[0];
  const candidateStart =
    first === undefined ? null : (after ?? steps[first - 1]?.created_at ?? steps[first]!.created_at);
  const spans = useMemo(
    () => (candidateStart === null ? [] : stepSpans(work.map((i) => steps[i]!.created_at), candidateStart)),
    [work, steps, candidateStart],
  );

  // null shows every step, also the ones that load later.
  const [shownCount, setShownCount] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<ReplaySpeed>(1);
  // The real ms played of the live step. The ref is the clock; the state
  // re-renders the live row.
  const [elapsed, setElapsed] = useState(0);
  const elapsedRef = useRef(0);
  const total = work.length;
  // A failed or partial load, or a candidate with no work, says nothing about the next one.
  useRememberedCount(STEPS_LAYOUT_KEY, !loading && !failed && total > 0 ? total : null);
  const count = shownCount === null ? total : Math.min(shownCount, total);

  // Run the live step for its real time over the speed, then end it. A pause
  // or a new speed keeps the time played so far.
  useEffect(() => {
    if (!playing || count >= total) return;
    const span = spans[count]!;
    const step = steps[work[count]!]!;
    const streamFrom =
      stepCategory(step) === "model" && step.response != null ? thinkingMs(span.ms, step.response.length) : Infinity;
    const base = elapsedRef.current;
    const t0 = performance.now();
    let second = Math.floor(base / 1000);
    let frame = requestAnimationFrame(function tick(now) {
      const value = Math.min(span.ms, base + (now - t0) * speed);
      elapsedRef.current = value;
      // Streaming text moves each frame; a clock moves each second.
      if (value >= streamFrom || Math.floor(value / 1000) !== second) {
        second = Math.floor(value / 1000);
        setElapsed(value);
      }
      if (value < span.ms) frame = requestAnimationFrame(tick);
    });
    const timer = setTimeout(
      () => {
        elapsedRef.current = 0;
        setElapsed(0);
        if (count + 1 >= total) {
          setShownCount(null);
          setPlaying(false);
        } else setShownCount(count + 1);
      },
      Math.max(0, (span.ms - base) / speed),
    );
    return () => {
      cancelAnimationFrame(frame);
      clearTimeout(timer);
    };
  }, [playing, count, total, speed, spans, steps, work]);

  const resetClock = () => {
    elapsedRef.current = 0;
    setElapsed(0);
  };
  const seek = (next: number) => {
    setPlaying(false);
    resetClock();
    setShownCount(next >= total ? null : Math.max(0, next));
  };
  const togglePlay = () => {
    if (playing) {
      setElapsed(elapsedRef.current);
      return setPlaying(false);
    }
    if (count >= total) {
      resetClock();
      setShownCount(0);
    }
    setPlaying(true);
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.target instanceof HTMLInputElement) return;
    const rtl = getComputedStyle(e.currentTarget).direction === "rtl";
    const step = { ArrowLeft: rtl ? 1 : -1, ArrowRight: rtl ? -1 : 1 }[e.key as "ArrowLeft"];
    if (step) seek(count + step);
    else if (e.key === "Home") seek(0);
    else if (e.key === "End") seek(total);
    else return;
    e.preventDefault();
  };

  if (work.length === 0 || candidateStart === null) {
    if (loading) {
      return (
        <div className="relative flex min-h-0 flex-1 flex-col">
          <ReplaySkeleton />
          <WaitProgress wait={wait} label={waitLabel} floating />
        </div>
      );
    }
    return (
      <p className="px-4 py-6 text-center text-xs text-muted-foreground">
        {failed
          ? msg("replay.load_failed")
          : capped
            ? msg("replay.candidate.too_long")
            : msg("replay.candidate.empty")}
      </p>
    );
  }
  const liveShown = shownCount !== null && count < total && (playing || elapsed > 0);
  const rows = liveShown ? count + 1 : count;
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div
        role="toolbar"
        aria-label={msg("replay.position")}
        onKeyDown={onKeyDown}
        className="flex shrink-0 items-center gap-1 border-b border-border/50 px-3 py-1.5"
      >
        <HoverTooltip label={msg(playing ? "replay.pause" : "replay.play")}>
          <button
            type="button"
            onClick={togglePlay}
            aria-label={msg(playing ? "replay.pause" : "replay.play")}
            className={cn(TRANSPORT_BUTTON, "text-foreground")}
          >
            <IconSwap id={playing ? "pause" : "play"}>
              {playing ? (
                <Pause className="size-4" weight="fill" aria-hidden />
              ) : (
                <Play className="size-4 rtl:-scale-x-100 group-hover/btn:translate-x-0.5 rtl:group-hover/btn:-translate-x-0.5" weight="fill" aria-hidden />
              )}
            </IconSwap>
          </button>
        </HoverTooltip>
        <HoverTooltip label={msg("replay.back")}>
          <button
            type="button"
            onClick={() => seek(count - 1)}
            disabled={count === 0}
            aria-label={msg("replay.back")}
            className={TRANSPORT_BUTTON}
          >
            <CaretLeft className="size-3.5 rtl:-scale-x-100 group-hover/btn:-translate-x-0.5 rtl:group-hover/btn:translate-x-0.5" aria-hidden />
          </button>
        </HoverTooltip>
        <HoverTooltip label={msg("replay.forward")}>
          <button
            type="button"
            onClick={() => seek(count + 1)}
            disabled={count >= total}
            aria-label={msg("replay.forward")}
            className={TRANSPORT_BUTTON}
          >
            <CaretRight className="size-3.5 rtl:-scale-x-100 group-hover/btn:translate-x-0.5 rtl:group-hover/btn:-translate-x-0.5" aria-hidden />
          </button>
        </HoverTooltip>
        <input
          type="range"
          min={0}
          max={total}
          value={count}
          onChange={(e) => seek(Number(e.target.value))}
          aria-label={msg("replay.position")}
          aria-valuetext={formatMsg("replay.step_of", { current: String(count), total: String(total) })}
          className="mx-1.5 h-1 min-w-0 flex-1 cursor-pointer accent-[var(--primary)]"
        />
        <span className="shrink-0 text-[0.6875rem] tabular-nums text-muted-foreground">
          {formatMsg("replay.step_of", { current: String(count), total: String(total) })}
        </span>
        <HoverTooltip label={msg("replay.speed")}>
          <button
            type="button"
            onClick={() => setSpeed(REPLAY_SPEEDS[(REPLAY_SPEEDS.indexOf(speed) + 1) % REPLAY_SPEEDS.length]!)}
            aria-label={msg("replay.speed")}
            className={cn(TRANSPORT_BUTTON, "w-auto min-w-9 px-1.5 font-mono text-[0.6875rem] tabular-nums")}
            dir="ltr"
          >
            {speed}×
          </button>
        </HoverTooltip>
      </div>
      <AgentThread streaming={playing} scrollDeps={[rows, elapsed]} className="px-4">
        <div role="log" aria-label={msg("replay.tab.implementation")} className="-mt-1 flex flex-col gap-3 pb-2">
          {work.slice(0, rows).map((index, position) => {
            const live = liveShown && position === count;
            return (
              <StepItem
                key={steps[index]!.step_id}
                step={steps[index]!}
                base={bases[index] ?? null}
                optimizationId={optimizationId}
                source={source}
                diffCache={diffCache}
                gutter={elapsedSince(candidateStart, spans[position]!.start)}
                enter={playing}
                live={live}
                elapsed={live ? elapsed : 0}
                ms={live ? spans[position]!.ms : 0}
                active={live && playing}
              />
            );
          })}
          {loading && !wait && (
            <SkeletonStatus label={msg("replay.loading")}>
              <StepBones rows={2} />
            </SkeletonStatus>
          )}
          {failed && <p className="text-xs text-destructive">{msg("replay.load_failed")}</p>}
          {capped && <p className="text-xs text-muted-foreground">{msg("replay.candidate.too_long")}</p>}
        </div>
        {/* Outside the log, so a screen reader does not hear each tick. */}
        <WaitProgress wait={wait} label={waitLabel} className="pb-2" />
      </AgentThread>
    </div>
  );
}
