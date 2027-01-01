/*
 * The Terminal tabs' shells. Each Terminal tab of the pane is one shell on the Mac, by
 * number: shell 0 is the chat's first shell, the one the agent and the Run button type into.
 */

/** The backend takes tab numbers 0 to 99. */
export const MAX_TAB = 99;

let paneChats = 0;

/**
 * Number one chat of a pane. A chat switch mounts a new pane, so the count is for the whole
 * page: with a count in each pane, a new chat would take the shells of an older new chat.
 *
 * Returns:
 *   A number that no other chat of a pane has.
 */
export const newPaneChat = () => ++paneChats;

/**
 * The pane tab that shows a shell: `terminal` is the agent's shell 0, `terminal#2` is 1.
 *
 * Args:
 *   tab: The shell's tab number.
 *
 * Returns:
 *   The pane tab's id.
 */
export const terminalId = (tab: number) => (tab === 0 ? "terminal" : `terminal#${tab + 1}`);

/**
 * How many shells the Terminal tabs show. A split tab's `ref` lists its shells after the first.
 *
 * Args:
 *   tabs: The pane's opened tabs.
 *
 * Returns:
 *   The number of shells.
 */
const shellCount = (tabs: ReadonlyArray<{ kind: string; ref?: string | null }>) =>
  tabs.reduce((n, t) => (t.kind === "terminal" ? n + 1 + (t.ref ? t.ref.split(",").length : 0) : n), 0);

/**
 * Whether one more Terminal tab has no shell number left on the backend.
 *
 * Args:
 *   tabs: The pane's opened tabs.
 *
 * Returns:
 *   True at the limit.
 */
export const terminalsFull = (tabs: ReadonlyArray<{ kind: string; ref?: string | null }>) =>
  shellCount(tabs) > MAX_TAB;

/**
 * Whether a new Terminal tab must have an extra shell number. The agent's shell lives on when
 * its tab closes, so a new tab after that close gets a shell of its own.
 *
 * Args:
 *   tabs: The pane's opened tabs.
 *   closed: The user closed the agent's Terminal tab.
 *
 * Returns:
 *   False when the agent's shell is new, or when only its number is free.
 */
export const needsOwnShell = (
  tabs: ReadonlyArray<{ id: string; kind: string; ref?: string | null }>,
  closed: boolean,
) => tabs.some((t) => t.id === terminalId(0)) || (closed && shellCount(tabs) < MAX_TAB);

/**
 * The query that picks a tab's shell on the backend; tab 0 needs none.
 *
 * Args:
 *   tab: The tab number.
 *   params: Other query values.
 *
 * Returns:
 *   The query, with its `?`, or an empty string.
 */
export function tabQuery(tab: number, params: Record<string, string | number> = {}): string {
  const all = tab === 0 ? params : { ...params, tab };
  const text = new URLSearchParams(Object.entries(all).map(([k, v]) => [k, String(v)])).toString();
  return text ? `?${text}` : "";
}

/**
 * The number for one more split shell. It counts down from the last number, because a new tab
 * takes the first free one.
 *
 * Args:
 *   used: The shells that the pane's tabs show.
 *
 * Returns:
 *   The number, or null at the limit.
 */
export function freeShell(used: readonly number[]): number | null {
  for (let n = MAX_TAB; n > 0; n--) if (!used.includes(n)) return n;
  return null;
}
