/**
 * How a chat's messages group into transcript blocks: a user message and
 * the agent's work after it, kept apart so the tests pin the rules.
 */

interface PairMessage {
  role: "assistant" | "user";
  content: string;
  hidden?: boolean;
  proposedPlan?: boolean;
  requests?: readonly unknown[];
  notices?: ReadonlyArray<{ level: string; wake?: true }>;
}

/** The hidden user turn that follows finished background work; the same text as ``BACKGROUND_WAKE``. */
export const WAKE_TEXT = "[The background work finished; I typed nothing.]";

/** A later reply replaces an update shorter than this, as in T3 Code. */
const BRIEF_UPDATE_CHARS = 400;

export type Pair<M extends PairMessage> = {
  key: string;
  user: { msg: M; index: number } | null;
  agent: M | null;
  /** Replies before ``agent`` in the same work block, oldest first. */
  earlier: M[];
  /** Places in ``earlier`` of the real replies that background work followed; their text stays on view. */
  kept?: number[];
  /** Turns that background work started are in this block; their cards stay on view. */
  wakes?: true;
};

const isWake = (m: PairMessage) => Boolean(m.notices?.some((n) => n.wake));

/** A turn that shows something the fold must not hide: a card that waits, or a problem. */
const mustStay = (m: PairMessage) =>
  Boolean(m.proposedPlan || m.requests?.length || m.notices?.some((n) => n.level !== "info"));

/**
 * Group messages into blocks of one user message and the agent's replies.
 *
 * A hidden user turn is the app carrying on for the user (the wizard's next
 * screen), so its reply joins the work block before it. Blocks break only
 * where the user spoke.
 *
 * A wake after background work is different: the reply before it answered the
 * user, so it is kept on view. Only a short update between two wakes folds.
 *
 * The local engine starts such a turn with a notice and no user turn. With
 * ``fold``, that turn joins the block above it once its reply ended.
 *
 * Args:
 *   messages: The chat's messages, oldest first.
 *   fold: Fold the background updates of the local engine.
 *   streaming: The last message is still being written.
 *
 * Returns:
 *   The blocks, oldest first, each keyed by its position.
 */
export function pairMessages<M extends PairMessage>(
  messages: readonly M[],
  fold = false,
  streaming = false,
): Array<Pair<M>> {
  const result: Array<Pair<M>> = [];
  let currentUser: { msg: M; index: number } | null = null;
  let continuing = false;
  let woke = false;
  let seq = 0;
  messages.forEach((m, idx) => {
    if (m.role === "user") {
      if (currentUser) {
        result.push({ key: `t-${seq++}`, user: currentUser, agent: null, earlier: [] });
      }
      continuing = Boolean(m.hidden && result.at(-1)?.agent);
      woke = continuing && m.content === WAKE_TEXT;
      currentUser = m.hidden ? null : { msg: m, index: idx };
    } else {
      const last = result.at(-1);
      const newest = idx === messages.length - 1;
      const update =
        fold &&
        !currentUser &&
        isWake(m) &&
        Boolean(last?.agent && !mustStay(last.agent)) &&
        !(newest && (streaming || !m.content.trim()));
      if ((continuing || update) && last?.agent) {
        const at = last.earlier.length;
        const text = last.agent.content.trim();
        const first = update ? text !== "" && last.earlier.every((e) => !e.content.trim()) : at === 0;
        const long = text.length >= BRIEF_UPDATE_CHARS || (update && text.includes("!["));
        const keep = (woke || update) && (first || long);
        result[result.length - 1] = {
          ...last,
          agent: m,
          earlier: [...last.earlier, last.agent],
          ...(keep && { kept: [...(last.kept ?? []), at] }),
          ...(update && { wakes: true }),
        };
      } else {
        result.push({ key: `t-${seq++}`, user: currentUser, agent: m, earlier: [] });
      }
      currentUser = null;
      continuing = false;
    }
  });
  if (currentUser) {
    result.push({ key: `t-${seq++}`, user: currentUser, agent: null, earlier: [] });
  }
  return result;
}
