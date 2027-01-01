"use client";

import * as React from "react";
import { motion } from "motion/react";

import { CaretRight } from "@/shared/ui/icons";

import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { FOCUS_RING } from "@/shared/lib/focus-ring";
import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { formatMsg, msg } from "@/shared/lib/messages";
import type { ActivityKind } from "@/shared/lib/activity-summary";
import { groupByNarration, type NarrationPart } from "@/shared/lib/narration";
import {
  interleaveThinking,
  joinExploration,
  latestHeading,
  mergeAdjacentThinking,
} from "@/shared/lib/thinking-segments";

import { ActivityGroup } from "./activity-steps";
import { ChatFindContext, holdsQuery } from "./chat-find";
import { CLOSE_S, OPEN_S, Reveal } from "./reveal";
import { RevealText } from "./reveal-text";
import { formatSpan, lastLine, ThinkingSection } from "./thinking-section";
import { deniedCount } from "./denied-count";
import { DeniedCount } from "./denied-count-note";
import {
  blockWorkMs,
  earliestStart,
  nextTurnClock,
  turnStart,
  type TurnClock,
} from "./turn-timing";
import type { AgentThinking, AgentToolCall } from "./types";

/** One stretch of a turn's thinking, placed by the tool calls before it. */
export type TurnThinking = AgentThinking & { toolsBefore: number };

/** A finished thinking segment and its place among the turn's segments. */
type Row = TurnThinking & { order: number };

type Step = {
  call: AgentToolCall;
  isRetry: boolean;
  index: number;
  card?: boolean;
};

/** A finished earlier turn of the same work block, shown inside its history. */
export interface EarlierTurn {
  thinking: readonly TurnThinking[];
  steps: Step[];
  plan?: string;
  narration?: readonly NarrationPart[];
  answer: React.ReactNode;
  /** The answer as written, for the find bar. */
  text?: string;
  /** The answer stays on view when the history folds: background work woke the agent after it. */
  keepAnswer?: boolean;
  /** Backend-measured duration of that turn. */
  durationMs?: number | null;
}

interface TurnActivityProps {
  /** Every thinking segment of the turn, oldest first, with reasoning or not. */
  thinking: readonly TurnThinking[];
  /**
   * Each call with its index among the turn's tool calls. A ``card`` call
   * renders on its own at its place in the history; every other call is a
   * one-line step.
   */
  steps: Step[];
  /** The turn is still running. */
  streaming: boolean;
  /** The final answer is streaming in, so the "Thinking" line gives way to it. */
  answering?: boolean;
  /** What the agent said it will do, the first line of the history. */
  plan?: string;
  /** What the agent said between its calls; each part heads the steps after it. */
  narration?: readonly NarrationPart[];
  renderStep: (call: AgentToolCall, ctx: { isRetry: boolean }) => React.ReactNode;
  /** Draws narration as the chat draws an answer; without it the text shows as written. */
  renderNarration?: (text: string) => React.ReactNode;
  /** What kind of step a call is, for the burst's summary line. */
  stepKind?: (call: AgentToolCall) => ActivityKind;
  /** The running step's line for its group's header, as Codex shows "Running npm test". */
  stepLabel?: (call: AgentToolCall) => string | null;
  /** Backend-measured turn duration; the history's own span wins when longer. */
  durationMs?: number | null;
  /** The turn's start, when the caller knows it better than the steps do. */
  startedAt?: number | null;
  /** Earlier turns of the same work block, shown before this one. */
  earlier?: readonly EarlierTurn[];
}

// Mirrors Codex's local turn: a "Working" line ("Working for 14s" after the
// first second) over what the agent said and the tools it ran, then a single
// shimmering line at the bottom naming what it is thinking about, which gives
// way to a running tool or to the answer. Each finished stretch of reasoning
// becomes one folded "Thought for Ns" row at its place among the tools
// (SKY-773). The stretch still open is that row, live: it stands open on its
// newest line and folds when the stretch ends (SKY-1338). Once the answer
// starts, the history folds behind one "Worked for 39s" row with a chevron
// and a full-width rule; cards and failed steps stay out.

export function TurnActivity({
  thinking,
  steps,
  streaming,
  answering = false,
  plan,
  narration = [],
  renderStep,
  renderNarration,
  stepKind,
  stepLabel,
  durationMs,
  startedAt = null,
  earlier = [],
}: TurnActivityProps) {
  // A card can wait on the user long after the turn ended, so only steps
  // count; the coding tool's card keeps working after the turn, so it keeps
  // the header live.
  const allSteps = earlier.length ? [...earlier.flatMap((t) => t.steps), ...steps] : steps;
  const isLive =
    streaming ||
    allSteps.some(({ call, card }) => call.working || (!card && call.status === "running"));
  const [nowTs, setNowTs] = React.useState(() => Date.now());
  const [mountedAt] = React.useState(() => Date.now());
  // One start for the whole turn, so the live timer only ever counts up.
  // Earlier turns add their own work time instead, so the wait before this
  // turn never counts.
  const computedStart = earliestStart(startedAt, turnStart(thinking, steps));
  const [clock, setClock] = React.useState<TurnClock>(() => ({ start: computedStart, streaming }));
  const [clockTurns, setClockTurns] = React.useState(earlier.length);
  if (clockTurns !== earlier.length) setClockTurns(earlier.length);
  const turnJoined = earlier.length > clockTurns;
  const nextClock = nextTurnClock(clock, computedStart, streaming, turnJoined);
  if (nextClock !== clock) setClock(nextClock);
  const { start } = nextClock;

  React.useEffect(() => {
    if (!isLive) return;
    const id = setInterval(() => setNowTs(Date.now()), 1000);
    return () => clearInterval(id);
  }, [isLive]);

  // A card that renders nothing (the ask-user call, a setup write that
  // changed nothing) is no piece: it would cut the steps around it into two
  // groups with nothing between them (SKY-743).
  const shown = (list: Step[]) =>
    list.filter((s) => !s.card || renderStep(s.call, { isRetry: s.isRetry }) !== null);
  // A card can drop out after it rendered (a write that ended with nothing to
  // show) and join the rows around it into the first one's row. ``joined``
  // maps that row to the segments it holds, so the open state, kept by turn
  // and segment, follows the row the reader opened. As in Codex, a turn lays
  // out the same while it runs and after it ends, so nothing moves at the end.
  // Only the row that just finished stays apart while it folds shut.
  const layOut = (rows: Row[], list: Step[], turn: number, parts: readonly NarrationPart[]) => {
    const laidOut = interleaveThinking(rows, shown(list));
    const apart = (segment: Row) => `${turn}:${segment.order}` === settling;
    const joined = new Map<number, number[]>();
    let group: number[] | null = null;
    for (const piece of laidOut) {
      if (piece.kind !== "thinking") {
        group = null;
        continue;
      }
      const alone = apart(piece.segment);
      if (!group || alone) {
        group = [];
        joined.set(piece.segment.order, group);
      }
      group.push(piece.segment.order);
      if (alone) group = null;
    }
    const explore = (step: Step) => isExplore(stepKind?.(step.call) ?? "tool");
    return {
      pieces: groupByNarration(
        joinExploration(mergeAdjacentThinking(laidOut, apart), explore, apart),
        parts,
      ),
      joined,
    };
  };
  // The segments that streamed live in this turn, by turn index.
  const [wasLive, setWasLive] = React.useState<ReadonlySet<string>>(() => new Set());
  const lastKey = `${earlier.length}:${thinking.length - 1}`;
  // When Pi restarts a thinking block, appendReasoning's ``replace`` empties
  // the live segment; its row stays and folds shut.
  const liveRow = liveThinking(thinking, wasLive.has(lastKey));
  if (liveRow && !wasLive.has(lastKey)) setWasLive(new Set(wasLive).add(lastKey));
  // The row that just stopped being live keeps its own node until its close
  // motion ends. Joined at once, it would vanish with no fold, or drop a row
  // the reader opened into a closed group.
  const liveKey = liveRow ? lastKey : null;
  const [lastLive, setLastLive] = React.useState<string | null>(null);
  const [settling, setSettling] = React.useState<string | null>(null);
  if (liveKey !== lastLive) {
    setLastLive(liveKey);
    if (lastLive !== null) setSettling(lastLive);
  }
  React.useEffect(() => {
    if (settling === null) return;
    const id = setTimeout(() => setSettling(null), ROW_CLOSE_MS);
    return () => clearTimeout(id);
  }, [settling]);
  const thinkingRows = finishedThinking(thinking);
  const current = layOut(thinkingRows, steps, earlier.length, narration);
  // The live row goes last, where the stretch ends: it keeps its node (and
  // its fold motion) when it finishes and the next tool lands after it.
  const pieces = liveRow
    ? [...current.pieces, { kind: "thinking" as const, segment: liveRow }]
    : current.pieces;
  const earlierLaidOut = earlier.map((t, i) =>
    layOut(finishedThinking(t.thinking), t.steps, i, t.narration ?? []),
  );
  // The reader's open or closed choice per row, by turn and segment. A steer
  // moves this turn into ``earlier`` under the same index, so an opened row
  // stays open there and the new turn's rows start folded.
  const [openRows, setOpenRows] = React.useState<ReadonlyMap<string, boolean>>(() => new Map());
  // The groups that took in a row the reader opened, by turn and first call.
  // Such a group opens too, and stays open until the reader closes it.
  const [openedGroups, setOpenedGroups] = React.useState<ReadonlySet<string>>(() => new Set());
  // Every call counts, also a dropped card, so the header does not leave
  // and come back when a running write ends with nothing to show. A thinking
  // row counts only once the turn ends: a live segment can reopen (ReActV2's
  // message_reset) and take its row away again (SKY-773).
  const hasHistory =
    Boolean(plan) ||
    narration.some((p) => p.text.trim()) ||
    steps.length > 0 ||
    earlier.length > 0 ||
    (!isLive && thinkingRows.length > 0);
  const running = steps.some(({ call }) => call.status === "running");
  const settled = useSettled(running);
  // The settle wait keeps a line that shows from blinking out for a fast
  // tool. A line that does not show (the live row just ended into the tool)
  // stays off at once; else it would flash in for the wait.
  const [lineShown, setLineShown] = React.useState(false);
  const toolRunning = running && (settled || !lineShown);
  // The live row shows the reasoning, so the line steps aside for it.
  const showThinking = streaming && !answering && !toolRunning && !liveRow;
  if (showThinking !== lineShown) setLineShown(showThinking);
  // Codex folds the history once the final answer starts; Settings can keep it open, and a
  // click overrides both.
  const [openChoice, setOpenChoice] = React.useState<boolean | null>(null);
  const { keepStepsOpen } = useDevicePrefs();
  const foldable = !isLive || answering;
  // The find bar opens the folded work that holds its text, for as long as it looks for it.
  const query = React.useContext(ChatFindContext);
  const stepFound = ({ call }: Step) => holdsQuery(query, call.tool, call.reason, call.payload);
  const found =
    query !== "" &&
    [...earlier, { thinking, steps, plan, narration, text: "" }].some(
      (t) =>
        holdsQuery(query, t.plan, t.text) ||
        t.narration?.some((part) => holdsQuery(query, part.text)) ||
        t.thinking.some((s) => holdsQuery(query, s.reasoning)) ||
        t.steps.some(stepFound),
    );
  const historyOpen = !foldable || found || (openChoice ?? keepStepsOpen);
  // Codex shows no header until the turn has history to show; a live row
  // still shows, alone.
  const headerless = isLive && !hasHistory;

  type Laid = ReturnType<typeof layOut>;
  type Piece = Laid["pieces"][number];
  type Inner = NonNullable<Extract<Piece, { kind: "steps" }>["thinking"]>;

  // ``inner`` holds the thinking rows inside an exploration run, each placed
  // before the step at its ``before`` index within ``group``.
  const renderBurst = (group: Step[], inner: Inner, turn: number, joined: Laid["joined"]) => {
    const kinds = group.map(({ call }) => stepKind?.(call) ?? "tool");
    const explore = kinds.every(isExplore);
    const running = group.findLast(({ call }) => call.status === "running")?.call;
    const groupKey = `${turn}:${group[0]?.call.id}`;
    const opened =
      openedGroups.has(groupKey) ||
      inner.some((t) => choiceFor(rowKeys(t.segment, turn, joined)) === true);
    // The updater form: two groups can open in one render.
    if (opened && !openedGroups.has(groupKey))
      setOpenedGroups((prev) => (prev.has(groupKey) ? prev : new Set(prev).add(groupKey)));
    const holds =
      query !== "" &&
      (group.some(stepFound) || inner.some((t) => holdsQuery(query, t.segment.reasoning)));
    return (
      <div
        key={`steps-${group[0]?.call.id}`}
        className="contents"
        data-find-group={holds || undefined}
      >
        <ActivityGroup
          // With both set and no click yet, the group stands open.
          autoOpen={opened}
          stayOpen={opened}
          activeLabel={
            explore
              ? msg("shared.agent.exploring")
              : (running && stepLabel?.(running)) || undefined
          }
          title={explore ? exploredTitle(kinds) : undefined}
          steps={group.map(({ call }, i) => ({ kind: kinds[i] ?? "tool", status: call.status }))}
        >
          {group.map(({ call, isRetry }, i) => (
            <React.Fragment key={call.id}>
              {inner.filter((t) => t.before === i).map((t) => renderRow(t.segment, turn, joined))}
              <div
                className="contents"
                data-find-step={(query !== "" && holdsQuery(query, call.payload)) || undefined}
              >
                {renderStep(call, { isRetry })}
              </div>
            </React.Fragment>
          ))}
          {inner
            .filter((t) => t.before >= group.length)
            .map((t) => renderRow(t.segment, turn, joined))}
        </ActivityGroup>
      </div>
    );
  };

  const rowKeys = (segment: Row, turn: number, joined: Laid["joined"]) =>
    (joined.get(segment.order) ?? [segment.order]).map((o) => `${turn}:${o}`);
  // The reader's choice for a row. Undefined leaves the row to its own
  // default: open while live.
  const choiceFor = (rows: string[]) => {
    const choices = rows.map((r) => openRows.get(r));
    return choices.includes(true) ? true : choices.includes(false) ? false : undefined;
  };

  const renderRow = (segment: Row, turn: number, joined: Laid["joined"]) => {
    const rows = rowKeys(segment, turn, joined);
    const open = holdsQuery(query, segment.reasoning) || choiceFor(rows);
    return (
      <ThinkingSection
        key={`thinking-${segment.order}`}
        thinking={segment}
        compact
        open={open}
        onOpenChange={(next) =>
          setOpenRows((prev) => {
            const out = new Map(prev);
            for (const r of rows) out.delete(r);
            out.set(`${turn}:${segment.order}`, next);
            return out;
          })
        }
      />
    );
  };

  const renderPiece = (piece: Piece, turn: number, joined: Laid["joined"]) =>
    piece.kind === "thinking" ? (
      renderRow(piece.segment, turn, joined)
    ) : piece.kind === "card" ? (
      // A card whose component renders nothing when it mounts leaves no padded gap.
      <div key={`card-${piece.step.call.id}`} className="py-3.5 empty:hidden">
        {renderStep(piece.step.call, { isRetry: piece.step.isRetry })}
      </div>
    ) : piece.kind === "steps" ? (
      splitExploration(piece.steps, (step) => isExplore(stepKind?.(step.call) ?? "tool")).map(
        ({ from, steps: group }) =>
          renderBurst(
            group,
            (piece.thinking ?? [])
              .filter((t) => t.before > from && t.before < from + group.length)
              .map((t) => ({ ...t, before: t.before - from })),
            turn,
            joined,
          ),
      )
    ) : piece.kind === "narrated" ? (
      // One step as Codex shows it: what the agent said, then one group for
      // all the calls it led to, with no exploration split, so a long turn
      // reads as a few steps.
      <div key={`narrated-${piece.toolsBefore}`} className="flex flex-col">
        {renderNarration ? (
          <div className="pt-3.5 pb-1">{renderNarration(piece.text)}</div>
        ) : (
          <RevealText
            text={piece.text}
            animate={false}
            className="block pt-3.5 pb-1 text-sm leading-relaxed whitespace-pre-wrap text-foreground"
          />
        )}
        {piece.steps.length > 0
          ? renderBurst(piece.steps, piece.thinking, turn, joined)
          : piece.thinking.map((t) => renderRow(t.segment, turn, joined))}
      </div>
    ) : null;

  const renderPlan = (text: string | undefined, key: string) =>
    text ? (
      <RevealText
        key={key}
        text={text}
        animate={false}
        className="block py-3.5 text-sm leading-relaxed text-foreground"
      />
    ) : null;
  const planLine = renderPlan(plan, "plan");
  // Codex puts 16px between the "Worked for" row and the history, inside the
  // fold so it closes with it; a plan's own padding already holds most of it.
  const planFirst = Boolean(earlier.length ? earlier[0]?.plan : plan);

  // The fold hides only what sits between the cards. A card waits on the
  // user, so it keeps one place in the tree and never remounts when the turn
  // folds; a failed step must not hide behind a fold either.
  const fold = (key: string, node: React.ReactNode, open = historyOpen) => (
    <Reveal key={`fold-${key}`} open={open} history>
      {node}
    </Reveal>
  );
  const renderFolded = (turn: number, { joined }: Laid) => (piece: Piece) =>
    piece.kind === "thinking" ? (
      fold(
        `thinking-${piece.segment.order}`,
        renderPiece(piece, turn, joined),
        // With no header, only the live row shows; once it ends it folds
        // away, unless the reader opened it.
        headerless
          ? piece.segment === liveRow || choiceFor(rowKeys(piece.segment, turn, joined)) === true
          : historyOpen,
      )
    ) : piece.kind === "card" ? (
      renderPiece(piece, turn, joined)
    ) : piece.kind === "steps" || piece.kind === "narrated" ? (
      <React.Fragment
        key={
          piece.kind === "steps"
            ? `steps-${piece.steps[0]?.call.id}`
            : `narrated-${piece.toolsBefore}`
        }
      >
        {fold("steps", renderPiece(piece, turn, joined))}
        {!historyOpen &&
          piece.steps
            .filter(({ call }) => call.status === "error")
            .map(({ call, isRetry }) => (
              // It shows once the fold's exit ends, so the step never shows twice.
              <motion.div
                key={call.id}
                initial={{ opacity: 0, height: 0 }}
                animate={{ opacity: 1, height: "auto" }}
                transition={{ duration: 0, delay: CLOSE_S }}
              >
                {renderStep(call, { isRetry })}
              </motion.div>
            ))}
      </React.Fragment>
    ) : null;

  const earlierNodes = earlier.map((turn, i) => (
    <React.Fragment key={`earlier-${i}`}>
      {turn.plan && fold(`plan-${i}`, renderPlan(turn.plan, `plan-${i}`))}
      {(earlierLaidOut[i]?.pieces ?? []).map(renderFolded(i, earlierLaidOut[i]!))}
      {turn.answer &&
        fold(
          `answer-${i}`,
          <div className="py-3.5">{turn.answer}</div>,
          turn.keepAnswer || historyOpen,
        )}
    </React.Fragment>
  ));

  const thinkingLine = showThinking ? (
    <ThinkingLine label={latestHeading(thinking) ?? msg("shared.agent.thinking")} />
  ) : (
    // The live row's own text changes per token, so a screen reader hears
    // "Thinking" from here, once.
    liveRow && (
      <p role="status" className="sr-only">
        {msg("shared.agent.thinking")}
      </p>
    )
  );

  // A row that just ended stays mounted, so it can fold away instead of
  // vanishing.
  if (headerless && !pieces.length) return thinkingLine || null;

  // Between a wizard screen's turns the panel keeps the block live after the
  // turn ended (its measured duration is in). The time holds still there: if it
  // counted the wait, it would drop back when the next turn joins the block.
  // A stopped or failed turn has no measured duration, so its time counts on
  // while the wizard still holds a move (a known gap of SKY-1206).
  const held = streaming && durationMs != null;
  const workedMs = blockWorkMs(
    earlier,
    { thinking, steps, durationMs, start: isLive ? (start ?? mountedAt) : start },
    isLive && !held ? nowTs : null,
  );
  const label = !isLive
    ? formatMsg("shared.agent.worked_for", { duration: formatSpan(workedMs) })
    : workedMs < 1000
      ? msg("shared.agent.working")
      : formatMsg("shared.agent.working_for", { duration: formatSpan(workedMs) });

  // Codex ends the turn's row with the actions its auto-review blocked.
  const denied = deniedCount(allSteps.map(({ call }) => call));

  if (!hasHistory && !headerless) {
    return start === null ? null : <Header label={label} denied={denied} />;
  }

  return (
    // Headerless, the turn holds only thinking rows. Once the last one has
    // folded away it takes no space, so the answer's gap does not double.
    <div
      className={headerless && !showThinking ? "hidden flex-col has-[button]:flex" : "flex flex-col"}
    >
      {!headerless && (
        <Header
          label={label}
          denied={denied}
          open={foldable ? historyOpen : undefined}
          onToggle={foldable ? () => setOpenChoice(!historyOpen) : undefined}
        />
      )}
      <div className="flex flex-col empty:hidden">
        {!headerless && fold("gap", <div aria-hidden className={planFirst ? "h-0.5" : "h-3.5"} />)}
        {earlierNodes}
        {plan && fold("plan", planLine)}
        {pieces.map(renderFolded(earlier.length, current))}
      </div>
      {thinkingLine}
    </div>
  );
}

/**
 * The segments that show as rows: those with reasoning, except the one still
 * being thought. ``order`` is the segment's place in the turn, a key that
 * holds when a dropped card merges the bursts around a row.
 */
function finishedThinking(thinking: readonly TurnThinking[]): Row[] {
  return thinking.flatMap((t, order) =>
    t.reasoning && !(t.streaming && t.endedAt === null) ? [{ ...t, order }] : [],
  );
}

/**
 * Hide the turn's last thinking when it only repeats the reply. A
 * text-protocol model's thought streams live as thinking, and with no tool
 * call that same thought ends the turn as the reply (SKY-1313).
 *
 * Args:
 *   thinking: The turn's segments, oldest first.
 *   reply: The turn's final answer.
 *
 * Returns:
 *   The segments, with the last one that has reasoning emptied when the
 *   reply equals it or starts with it and then a whitespace; the same array
 *   otherwise.
 */
export function withoutRepeatedReply<T extends { reasoning: string }>(
  thinking: readonly T[],
  reply: string,
): readonly T[] {
  const answer = reply.trim();
  const at = thinking.findLastIndex((t) => t.reasoning.trim());
  const thought = at < 0 ? "" : thinking[at]!.reasoning.trim();
  // A whole-word match only: the thought "Ok" does not repeat the reply "Okay, ...".
  const repeats = answer === thought || (answer.startsWith(thought) && /\s/.test(answer.charAt(thought.length)));
  if (!answer || !thought || !repeats) return thinking;
  // Emptied, not removed: the segment's start still counts for the turn's clock.
  return thinking.map((t, i) => (i === at ? { ...t, reasoning: "" } : t));
}

/**
 * The segment still being thought, as a row, once it has a line of text to
 * show. Until then (only a fence or bare markup) the thinking line stands
 * in, so the row never opens on a blank line.
 *
 * Args:
 *   thinking: The turn's thinking segments.
 *   shown: Whether the segment already showed as a row. Such a row stays
 *     while the segment is live, also with no text, so it can fold shut.
 *
 * Returns:
 *   The live row, or null.
 */
function liveThinking(thinking: readonly TurnThinking[], shown: boolean): Row | null {
  const order = thinking.length - 1;
  const last = thinking[order];
  return last?.streaming && last.endedAt === null && (shown || lastLine(last.reasoning))
    ? { ...last, order }
    : null;
}

/** Codex's exploration: reading and searching, which fold together into one "Exploring" unit. */
function isExplore(kind: ActivityKind): boolean {
  return kind === "read" || kind === "search";
}

/**
 * Split a burst into runs, so each run of exploration steps folds on its own,
 * as in Codex. ``from`` is the run's first index within the burst.
 */
function splitExploration<T>(
  steps: readonly T[],
  explore: (step: T) => boolean,
): Array<{ from: number; steps: T[] }> {
  const runs: Array<{ from: number; steps: T[] }> = [];
  steps.forEach((step, i) => {
    const last = runs.at(-1);
    if (last && explore(last.steps[0] as T) === explore(step)) last.steps.push(step);
    else runs.push({ from: i, steps: [step] });
  });
  return runs;
}

/** "Explored 2 files, 1 search", from the kinds of an exploration run. */
function exploredTitle(kinds: readonly ActivityKind[]): string {
  const files = kinds.filter((k) => k === "read").length;
  const searches = kinds.length - files;
  const parts = [
    files ? formatMsg("shared.agent.explored_files", { count: files }) : "",
    searches ? formatMsg("shared.agent.explored_searches", { count: searches }) : "",
  ].filter(Boolean);
  return formatMsg("shared.agent.explored", {
    items: new Intl.ListFormat(getActiveIntlLocale(), { style: "short", type: "unit" }).format(parts),
  });
}

// How long a finished row takes to fold shut before it joins the row or group
// around it. Under a header, the row's own disclosure closes it in OPEN_S;
// headerless, the history fold closes it in CLOSE_S. Wait for the longer one.
const ROW_CLOSE_MS = Math.max(OPEN_S, CLOSE_S) * 1000;

// Most wizard tools answer in tens of ms; swapping the "Thinking" line out
// for each of them made it blink and the turn jump.
const TOOL_SETTLE_MS = 300;

/** ``value`` once it has been true for a moment; false at once. */
function useSettled(value: boolean): boolean {
  const [settled, setSettled] = React.useState(false);
  React.useEffect(() => {
    if (!value) {
      setSettled(false);
      return;
    }
    const id = setTimeout(() => setSettled(true), TOOL_SETTLE_MS);
    return () => clearTimeout(id);
  }, [value]);
  return value && settled;
}

/**
 * The one line naming what the agent is thinking about, shimmering while it
 * does. Streamed reasoning shows in the live thinking row instead.
 */
function ThinkingLine({ label }: { label: string }) {
  return (
    <div className="flex min-w-0 max-w-full flex-col py-0.5 text-[0.8125rem] leading-5 text-muted-foreground">
      <div role="status" aria-live="polite" className="flex min-w-0 items-center">
        <span className="min-w-0 flex-1 truncate select-none agent-shimmer-text">{label}</span>
      </div>
    </div>
  );
}

/**
 * The turn's "Worked for" row; with ``onToggle`` it folds the history, as in Codex.
 * ``denied`` counts the actions the auto-review blocked, shown at the row's end.
 */
function Header({
  label,
  denied = 0,
  open,
  onToggle,
}: {
  label: string;
  denied?: number;
  open?: boolean;
  onToggle?: () => void;
}) {
  const rule =
    "flex w-full min-w-0 items-center gap-1.5 text-[0.8125rem] leading-5 tabular-nums text-muted-foreground";
  return (
    <div className="flex w-full min-w-0 items-center gap-2 border-b border-border/60 pb-2">
      {onToggle ? (
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          className={cn(rule, "w-auto cursor-pointer rounded-sm text-start transition-colors hover:text-foreground", FOCUS_RING)}
        >
          <span className="truncate">{label}</span>
          <CaretRight
            className={cn(
              "size-3 shrink-0 transition-transform duration-150",
              open ? "rotate-90" : "rtl:-scale-x-100",
            )}
            aria-hidden
          />
        </button>
      ) : (
        <span className={cn(rule, "w-auto")}>
          <span className="truncate">{label}</span>
        </span>
      )}
      <DeniedCount count={denied} />
    </div>
  );
}

// CompactionRow still imports it from here.
export { formatSpan };
