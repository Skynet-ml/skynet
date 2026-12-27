import type { ActivityPiece } from "./thinking-segments";

/**
 * What the agent said between its tool calls ("Let me check the tests"), as
 * Codex's commentary messages are. Each part heads the calls that come after
 * it, until the next part.
 */
export interface NarrationPart {
  text: string;
  /** How many of the turn's tool calls had started when this part began. */
  toolsBefore: number;
}

/**
 * Add a commentary delta to the turn's narration. A delta with no tool call
 * since the last part continues that part; after a call it starts a new one.
 *
 * Args:
 *   parts: The turn's parts so far.
 *   chunk: The commentary delta.
 *   toolCount: How many tool calls the turn has started.
 *   replace: How many UTF-16 units at the end of the last part the chunk
 *     replaces.
 *
 * Returns:
 *   The updated parts.
 */
export function appendNarration(
  parts: readonly NarrationPart[],
  chunk: string,
  toolCount: number,
  replace = 0,
): NarrationPart[] {
  const last = parts[parts.length - 1];
  if (!last || (!replace && last.toolsBefore !== toolCount)) {
    return [...parts, { text: chunk, toolsBefore: toolCount }];
  }
  const next = parts.slice();
  next[next.length - 1] = {
    ...last,
    text: last.text.slice(0, Math.max(0, last.text.length - replace)) + chunk,
  };
  return next;
}

/** One step group headed by what the agent said before its first call. */
export type NarratedPiece<S, T> = {
  kind: "narrated";
  text: string;
  /** The part's ``toolsBefore``, a key that holds while the group grows. */
  toolsBefore: number;
  steps: T[];
  /** Thinking rows held inside the group; each shows just before ``steps[before]``, or last. */
  thinking: Array<{ before: number; segment: S }>;
};

export type TurnPiece<S, T> = ActivityPiece<S, T> | NarratedPiece<S, T>;

/**
 * Fold a turn's steps under the narration before them, so a long turn reads
 * as a few steps ("Let me check the tests" over "Ran 6 commands") and not as
 * one long list of calls. A part goes before the first step that started
 * after it. The steps and thinking rows after a part join its group until the
 * next part or a card. A card stays on its own and ends the group. Thinking
 * just before a part joins that part's group, as the reasoning that led to it.
 * Steps before the first part keep their headerless bursts. The answer is not
 * a piece, so it never joins a group.
 *
 * Args:
 *   pieces: The turn's pieces from ``joinExploration``.
 *   narration: The turn's narration parts, oldest first.
 *
 * Returns:
 *   The pieces, with every step after a part moved into that part's group.
 *   With no narration, the pieces unchanged.
 */
export function groupByNarration<S, T extends { index: number }>(
  pieces: ReadonlyArray<ActivityPiece<S, T>>,
  narration: readonly NarrationPart[],
): Array<TurnPiece<S, T>> {
  const parts = narration.filter((p) => p.text.trim());
  if (!parts.length) return pieces.slice();
  const out: Array<TurnPiece<S, T>> = [];
  let group: NarratedPiece<S, T> | null = null;
  let bare: Extract<ActivityPiece<S, T>, { kind: "steps" }> | null = null;
  let pending: S[] = [];
  let n = 0;
  const openUntil = (index: number) => {
    while (n < parts.length && (parts[n]?.toolsBefore ?? 0) <= index) {
      const part = parts[n] as NarrationPart;
      group = {
        kind: "narrated",
        text: part.text.trim(),
        toolsBefore: part.toolsBefore,
        steps: [],
        thinking: [],
      };
      out.push(group);
      bare = null;
      n++;
    }
  };
  const flush = () => {
    for (const segment of pending) {
      if (group) group.thinking.push({ before: group.steps.length, segment });
      else out.push({ kind: "thinking", segment });
    }
    if (pending.length) bare = null;
    pending = [];
  };
  const add = (step: T, inner: S[]) => {
    openUntil(step.index);
    flush();
    if (group) {
      for (const segment of inner) group.thinking.push({ before: group.steps.length, segment });
      group.steps.push(step);
      return;
    }
    if (!bare) {
      bare = { kind: "steps", steps: [] };
      out.push(bare);
    }
    const at = bare.steps.length;
    if (inner.length) {
      bare.thinking = [
        ...(bare.thinking ?? []),
        ...inner.map((segment) => ({ before: at, segment })),
      ];
    }
    bare.steps.push(step);
  };
  for (const piece of pieces) {
    if (piece.kind === "thinking") {
      pending.push(piece.segment);
    } else if (piece.kind === "card") {
      openUntil(piece.step.index);
      flush();
      group = null;
      bare = null;
      out.push(piece);
    } else {
      piece.steps.forEach((step, i) =>
        add(
          step,
          (piece.thinking ?? []).filter((t) => t.before === i).map((t) => t.segment),
        ),
      );
    }
  }
  openUntil(Infinity);
  flush();
  return out;
}
