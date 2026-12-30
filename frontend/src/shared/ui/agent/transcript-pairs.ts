/**
 * How a chat's messages group into transcript blocks: a user message and
 * the agent's work after it, kept apart so the tests pin the rules.
 */

interface PairMessage {
  role: "assistant" | "user";
  content: string;
  hidden?: boolean;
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
};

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
 * Args:
 *   messages: The chat's messages, oldest first.
 *
 * Returns:
 *   The blocks, oldest first, each keyed by its position.
 */
export function pairMessages<M extends PairMessage>(messages: readonly M[]): Array<Pair<M>> {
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
      if (continuing && last?.agent) {
        const at = last.earlier.length;
        const keep = woke && (at === 0 || last.agent.content.trim().length >= BRIEF_UPDATE_CHARS);
        result[result.length - 1] = {
          ...last,
          agent: m,
          earlier: [...last.earlier, last.agent],
          ...(keep && { kept: [...(last.kept ?? []), at] }),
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
