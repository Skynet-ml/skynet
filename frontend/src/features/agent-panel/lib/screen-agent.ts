/**
 * One agent drives the whole setup in one conversation. Each screen it
 * reaches gets a turn of its own, and the agent's Continue / Back tools move
 * the wizard through the same code its buttons run.
 */

import type { AgentMessage } from "@/shared/ui/agent/types";

/** Skynet's tools whose result carries a form patch. A copy of `FORM_RESULT_TOOLS` in the backend's generalist.py. */
export const FORM_TOOLS: ReadonlySet<string> = new Set([
  "update_wizard_state",
  "stage_sample_dataset_datasets_samples",
  "set_column_roles_datasets_column_roles_post",
  "write_workspace_file",
  "edit_workspace_file",
  "exec_command",
  "write_stdin",
  "apply_patch",
  "create_github_repository_connectors_github_repos_post",
  "remember_for_later",
  "continue_to_next_screen",
]);

/** Skynet's tools whose result moves the wizard. */
export const SCREEN_MOVE_TOOLS: ReadonlySet<string> = new Set([
  "continue_to_next_screen",
  "go_back_to_screen",
]);

// Never shown, so not translated: the agent replies in the user's language
// either way, and one fixed text lets a reopened chat recognize it.
export const SCREEN_KICKOFF =
  "[The wizard opened this screen; I typed nothing.] If what you know is enough, fill this screen in and continue; otherwise ask me the one thing you need.";

// Starts the hidden turn that carries the agent's Back request to the screen
// it reopens. The server stores no hidden flag, so this text marks the turn.
const SCREEN_BACK = "[The wizard went back to this screen for your request; I typed nothing.] ";

// The server starts this turn by itself when a chat's background agents end.
// Must match `WAKE_MARK` in the backend's `core/constants.py`.
export const BACKGROUND_WAKE = "[The background work finished; I typed nothing.]";

/** The hidden turn that hands the agent's Back request to the reopened screen. */
export function backRequest(request: string): string {
  return `${SCREEN_BACK}${request.trim()}`;
}

/**
 * Whether a screen opens with a kickoff turn. The Check screen does not: its
 * check starts as it opens, so a kickoff turn would have no result to explain
 * and could continue past the screen before the result lands. Only the
 * automatic failure message and the user's own messages start turns there.
 */
export function opensWithKickoff(screen: string): boolean {
  return screen !== "check";
}

/**
 * How a new setup chat starts on the screen the wizard opened. The screen a
 * restored setup reopens gets no kickoff, so it counts as started: a later
 * reload of the same screen must not send one either.
 *
 * Args:
 *   shown: The screen on view.
 *   reopened: The screen a restored setup reopened, or null.
 *
 * Returns:
 *   Whether the screen gets a kickoff, and the screens to count as started.
 */
export function newSetupChatStart(
  shown: string,
  reopened: string | null,
): { kickoff: boolean; kicked: string[] } {
  if (shown !== reopened && opensWithKickoff(shown)) return { kickoff: true, kicked: [] };
  return { kickoff: false, kicked: [shown] };
}

/** A reopened chat stores the wizard's kickoff and Back turns as user turns; they stay unshown. */
export function hideKickoffs(messages: AgentMessage[]): AgentMessage[] {
  return messages.map((m) =>
    m.role === "user" &&
    (m.content.trim() === SCREEN_KICKOFF ||
      m.content.trim() === BACKGROUND_WAKE ||
      m.content.startsWith(SCREEN_BACK.trim()))
      ? { ...m, hidden: true }
      : m,
  );
}

/**
 * Copy the tab copy's hidden marks onto the server copy. The server stores a
 * hidden turn (such as the agent's Back request) as a plain user turn.
 *
 * Args:
 *   server: The server's messages.
 *   tab: The tab copy's messages.
 *
 * Returns:
 *   The server's messages, each user turn hidden when its matching tab turn was.
 */
export function keepHiddenTurns(
  server: AgentMessage[],
  tab: readonly AgentMessage[],
): AgentMessage[] {
  const tabTurns = tab.filter((m) => m.role === "user");
  let next = 0;
  return server.map((m) => {
    if (m.role !== "user") return m;
    // The user turns keep their order, so each one matches the next tab turn with its text.
    const at = tabTurns.findIndex((t, i) => i >= next && t.content === m.content);
    if (at < 0) return m;
    next = at + 1;
    return tabTurns[at]?.hidden && !m.hidden ? { ...m, hidden: true } : m;
  });
}

/**
 * Split off a chat's last user turn when no reply follows it.
 *
 * Args:
 *   messages: The chat's messages.
 *
 * Returns:
 *   The messages before that turn, and the turn (null when the last message is no user turn).
 */
export function unansweredTurn(messages: AgentMessage[]): {
  kept: AgentMessage[];
  turn: AgentMessage | null;
} {
  const last = messages[messages.length - 1];
  if (last?.role !== "user") return { kept: messages, turn: null };
  return { kept: messages.slice(0, -1), turn: last };
}

/** A move the screen agent asked for, read from its tool result. */
export type ScreenNav =
  /**
   * ``to`` is the screen the wizard shows after the move. ``jump`` marks a
   * later screen the user returns to after a go-back edit.
   */
  | { action: "continue"; from: string; to?: string; jump?: boolean }
  | { action: "back"; from: string; screen: string; request: string };

/** What the wizard frame exposes so the agent can move it. */
export interface ScreenNavigator {
  /** The screen on view. */
  screen: string;
  /** The Continue button's handler, without its ascent.toml check: the server holds the agent's moves on that check. */
  forward: () => void;
  /** Jump back to an earlier screen. */
  goToScreen: (screen: string) => void;
  /** Jump forward to a later screen; the Continue button's checks, except the ascent.toml check, still apply. */
  goForwardTo: (screen: string) => void;
  /** The last agent write the wizard's form holds; absent means it holds every one. */
  pulse?: number;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Read a ``screen_nav`` move out of a tool result; null when there is none. */
export function parseScreenNav(result: unknown): ScreenNav | null {
  if (!isRecord(result) || !isRecord(result.screen_nav)) return null;
  const nav = result.screen_nav;
  const from = typeof nav.from === "string" ? nav.from : "";
  if (nav.action === "continue") {
    if (typeof nav.to !== "string" || !nav.to) return { action: "continue", from };
    return nav.jump === true
      ? { action: "continue", from, to: nav.to, jump: true }
      : { action: "continue", from, to: nav.to };
  }
  if (nav.action === "back" && typeof nav.screen === "string" && nav.screen) {
    const request = typeof nav.request === "string" ? nav.request : "";
    return { action: "back", from, screen: nav.screen, request };
  }
  return null;
}

/** Move the wizard as a screen agent asked, through the navigator's own handlers. */
export function runScreenNav(nav: ScreenNav, navigator: ScreenNavigator | null): void {
  if (!navigator) return;
  if (nav.action === "continue") {
    // The wizard may already have moved past the agent's screen by itself;
    // continuing again would skip the next one unseen.
    if (nav.from && nav.from !== navigator.screen) return;
    // A plain move's ``to`` comes from the turn-start snapshot, and this
    // turn's writes can change what Continue shows next, so only a return
    // jump goes by ``to``; every other move runs the Continue button.
    if (nav.jump && nav.to) navigator.goForwardTo(nav.to);
    else navigator.forward();
  } else navigator.goToScreen(nav.screen);
}

/**
 * Run the first waiting move once the navigator's form holds agent write ``tick``.
 * Returns the moves that still wait. The rest wait for the next navigator: a
 * Continue changes the screen only in a later render, so a second move run
 * against this navigator would check its ``from`` against the old screen.
 */
export function runPendingScreenNavs(
  pending: readonly ScreenNav[],
  navigator: ScreenNavigator | null,
  tick: number,
): readonly ScreenNav[] {
  const [first, ...rest] = pending;
  if (!first || !navigator || (navigator.pulse ?? Infinity) < tick) return pending;
  runScreenNav(first, navigator);
  return rest;
}

/**
 * The wizard's screens in order: the backend's ``_SCREEN_ORDER``, plus ``harden`` and ``schedule``.
 */
const SCREEN_ORDER: readonly string[] = [
  "brief",
  "artifact",
  "source",
  "plan",
  "optimizer",
  "models",
  "budget",
  "metric",
  "harden",
  "check",
  "schedule",
  "overview",
];

/** The later of two screens in the wizard's order; null when both are null. */
function laterScreen(a: string | null, b: string | null): string | null {
  if (a === null || b === null) return a ?? b;
  return SCREEN_ORDER.indexOf(a) > SCREEN_ORDER.indexOf(b) ? a : b;
}

/**
 * The screen the user returns to after an agent's go-back edit. The first
 * go-back sets it; a second go-back from a screen before it keeps it. A
 * go-back from a later screen replaces it, since the user moved past it. Any
 * other move keeps it until the wizard reaches it, even a Continue whose
 * jump the wizard holds.
 *
 * Args:
 *   current: The return screen so far, or null.
 *   nav: The move the agent asked for.
 *   shown: The screen the wizard shows when the move arrives. The user can
 *     move on while the agent works, so it can be later than ``nav.from``.
 *
 * Returns:
 *   The return screen after the move.
 */
export function nextReturnScreen(
  current: string | null,
  nav: ScreenNav,
  shown: string | null = null,
): string | null {
  if (nav.action !== "back") return current;
  return laterScreen(current, laterScreen(nav.from || null, shown));
}

/**
 * Whether the wizard reached the return screen: it shows that screen or a
 * later one, for example after a stepper jump past it.
 *
 * Args:
 *   returnScreen: The screen the user returns to.
 *   screen: The screen the wizard shows, or null.
 *
 * Returns:
 *   True when the return screen is no longer ahead of the wizard.
 */
export function reachedReturnScreen(returnScreen: string, screen: string | null): boolean {
  if (screen === null) return false;
  if (screen === returnScreen) return true;
  const here = SCREEN_ORDER.indexOf(screen);
  const there = SCREEN_ORDER.indexOf(returnScreen);
  return here >= 0 && there >= 0 && here > there;
}

/**
 * Where the setup's chat is kept for the tab: its id, the screens its agent
 * already had a turn on, and its messages. The server saves the chat like
 * any other, and the draft carries this copy to a reload or another device:
 * its id finds the server copy, and its started screens are not started over.
 */
export const SETUP_CHAT_KEY = "skynet.agent.setup-chat.v1";

/** The setup's chat as the tab keeps it. */
export interface SetupChat {
  id: string;
  kicked: string[];
  messages: AgentMessage[];
  /**
   * What each of the chat's wizard writes found on the form, by tool call
   * id: the before-state of each turn's edits, so the "Edited N files" card
   * and its Undo survive a reload.
   */
  ledger?: Record<string, Record<string, unknown>>;
}

/**
 * Keep only the before-states of the tool calls a chat still holds.
 *
 * Args:
 *   messages: The chat's messages.
 *   writeBefore: What each wizard write found on the form, by tool call id.
 *
 * Returns:
 *   The entries of the chat's own tool calls.
 */
export function setupChatLedger(
  messages: readonly AgentMessage[],
  writeBefore: Readonly<Record<string, Record<string, unknown>>>,
): Record<string, Record<string, unknown>> {
  const ledger: Record<string, Record<string, unknown>> = {};
  for (const message of messages) {
    for (const call of message.toolCalls ?? []) {
      const before = writeBefore[call.id];
      if (before) ledger[call.id] = before;
    }
  }
  return ledger;
}

// Browser storage holds about 5 MB per origin. The left setup's copy goes to
// localStorage as an escaped string inside the draft, next to everything
// else the app keeps there.
export const SETUP_CHAT_MAX_CHARS = 300_000;

/** The browser's own id for a setup chat until its first turn saves it on the server. */
export function newSetupChatId(): string {
  return `setup-${crypto.randomUUID()}`;
}

/** Whether an `open_page` route opens the setup wizard (SKY-631). */
export function opensSetup(path: string): boolean {
  return path.replace(/\/+$/, "") === "/submit";
}

/**
 * The chat that becomes the setup chat when the wizard opens after the agent
 * opened it from a chat (SKY-631). The same conversation continues in the
 * setup, so the chat history keeps one entry.
 *
 * Args:
 *   handoff: The chat whose agent opened the setup, or null.
 *   live: The chat on view as the wizard opens.
 *
 * Returns:
 *   The setup chat's id and messages, or null when the setup starts a new
 *   chat: no handoff, or the user moved to another chat. A chat that the
 *   server did not save gets a browser id; its next turn's server id
 *   replaces it.
 */
export function handedOverSetupChat(
  handoff: { id: string | null } | null,
  live: { id: string | null; messages: AgentMessage[] },
): { id: string; messages: AgentMessage[] } | null {
  if (!handoff || handoff.id !== live.id || live.messages.length === 0) return null;
  return { id: live.id ?? newSetupChatId(), messages: live.messages };
}

/**
 * The id the setup chat keeps when a turn's server conversation arrives. A
 * chat with no server copy yet takes the server's id, so the tab's copy and
 * the run it starts point at the saved conversation.
 *
 * Args:
 *   current: The setup chat's id, or null when no setup is open.
 *   serverId: The conversation the server saved the turn in.
 *   isActive: The turn's chat is the one on view, which in a setup is the setup chat.
 *
 * Returns:
 *   The id to keep, or null when nothing changes.
 */
export function adoptedSetupChatId(
  current: string | null,
  serverId: string,
  isActive: boolean,
): string | null {
  return current !== null && !isSavedSetupChat(current) && isActive ? serverId : null;
}

/**
 * Whether a setup chat id names a server conversation. A ``setup-`` id is the
 * browser's own: no turn saved the chat yet, its server copy failed to load,
 * or an older build kept the chat only in the tab. Its next turn saves it.
 */
export function isSavedSetupChat(id: string): boolean {
  return !id.startsWith("setup-");
}

/**
 * Whether the server's copy of a reopened setup chat may replace the tab's
 * copy on view: the chat is still the setup's, and no turn changed it.
 *
 * Args:
 *   setupId: The setup chat's id now.
 *   live: The chat on view.
 *   opened: The setup chat's id and the messages it opened with.
 *
 * Returns:
 *   True when the loaded copy may take over.
 */
export function setupChatUnchanged(
  setupId: string | null,
  live: { id: string | null; messages: readonly AgentMessage[] },
  opened: { id: string; messages: readonly AgentMessage[] },
): boolean {
  return setupId === opened.id && live.id === opened.id && live.messages === opened.messages;
}

/**
 * Whether the setup chat on view lost its server copy: its last turn failed
 * because the server has no conversation under its id (deleted elsewhere).
 *
 * Args:
 *   setupId: The setup chat's id now.
 *   liveId: The id of the chat on view.
 *   errorCode: The machine code of the chat's last error.
 *
 * Returns:
 *   True when the setup chat must move to a new browser id.
 */
export function setupChatGone(
  setupId: string | null,
  liveId: string | null,
  errorCode: string | null,
): boolean {
  return setupId !== null && liveId === setupId && errorCode === "agent.conversation.not_found";
}

/**
 * Write the setup's chat for the tab, within ``SETUP_CHAT_MAX_CHARS``. A chat
 * too long first loses its tool results and its ledger, then its oldest messages.
 */
export function encodeSetupChat(chat: SetupChat): string {
  const full = JSON.stringify(chat);
  if (full.length <= SETUP_CHAT_MAX_CHARS) return full;
  // The edits read each write's result, so without results the ledger is dead weight.
  const { ledger: _ledger, ...lean } = chat;
  const messages = lean.messages.map((m) =>
    m.toolCalls?.length
      ? { ...m, toolCalls: m.toolCalls.map(({ payload: _, ...call }) => call) }
      : m,
  );
  // Each message costs its own text plus one comma. The array has one comma
  // fewer than messages, so starting one below the empty chat makes the sum exact.
  let size = JSON.stringify({ ...lean, messages: [] }).length - 1;
  let start = messages.length;
  while (start > 0) {
    const next = size + JSON.stringify(messages[start - 1]).length + 1;
    if (next > SETUP_CHAT_MAX_CHARS) break;
    size = next;
    start--;
  }
  return JSON.stringify({ ...lean, messages: messages.slice(start) });
}

/** Read the setup's chat back; null when nothing usable is kept. */
export function decodeSetupChat(raw: string | null): SetupChat | null {
  if (!raw) return null;
  try {
    const value: unknown = JSON.parse(raw);
    if (!isRecord(value) || typeof value.id !== "string" || !value.id) return null;
    if (!Array.isArray(value.messages)) return null;
    const kicked = Array.isArray(value.kicked)
      ? value.kicked.filter((s): s is string => typeof s === "string")
      : [];
    const messages = value.messages.filter(
      (m): m is AgentMessage =>
        isRecord(m) &&
        (m.role === "user" || m.role === "assistant") &&
        typeof m.content === "string",
    );
    const ledger = isRecord(value.ledger)
      ? Object.fromEntries(Object.entries(value.ledger).filter(([, before]) => isRecord(before)))
      : {};
    return Object.keys(ledger).length
      ? {
          id: value.id,
          kicked,
          messages,
          ledger: ledger as Record<string, Record<string, unknown>>,
        }
      : { id: value.id, kicked, messages };
  } catch {
    return null;
  }
}

/**
 * The server id of a setup chat an older build kept: it has an id and no
 * messages, because the server saved the chat. Null for anything else.
 */
export function legacySetupChatId(raw: string | null): string | null {
  if (!raw) return null;
  try {
    const value: unknown = JSON.parse(raw);
    if (!isRecord(value) || typeof value.id !== "string" || !value.id) return null;
    return Array.isArray(value.messages) ? null : value.id;
  } catch {
    return null;
  }
}

/** A kickoff turn the panel sent, until the agent finishes it. */
export interface KickoffTurn {
  screen: string;
  /** Index of the kickoff's own message in the chat. */
  from: number;
  /** The agent started on it; a send takes a render to show as busy. */
  started: boolean;
}

/**
 * Follow a kickoff turn through the agent's busy flag.
 *
 * Returns:
 *   The turn still in flight, or null once it ended.
 */
export function trackKickoffTurn(turn: KickoffTurn | null, busy: boolean): KickoffTurn | null {
  if (!turn) return null;
  if (busy) return turn.started ? turn : { ...turn, started: true };
  return turn.started ? null : turn;
}

/** The screens the tab's copy counts as started: a kickoff still running does not count. */
export function storedKickedScreens(
  kicked: Iterable<string>,
  running: KickoffTurn | null,
): string[] {
  return [...kicked].filter((s) => s !== running?.screen);
}

/**
 * What the panel does with a message the wizard queued for the agent.
 *
 * Args:
 *   input.docked: The chat is on view, so the user sees the exchange.
 *   input.busy: A turn is running; two at once leave tool calls hanging.
 *   input.silent: A cloned run whose user has not written to the agent yet.
 *
 * Returns:
 *   "skip" drops it, "wait" holds it, "send" sends it now.
 */
export function autoFeedbackAction(input: {
  docked: boolean;
  busy: boolean;
  silent: boolean;
}): "skip" | "wait" | "send" {
  if (input.silent) return "skip";
  if (!input.docked || input.busy) return "wait";
  return "send";
}

/**
 * Whether the wizard may still give the agent its next turn.
 * Each screen the agent moves to runs as a turn of its own, so the chat shows
 * the setup as still working between them instead of a turn that ended.
 * A kickoff counts only when it can go out as soon as the current turn ends.
 *
 * Args:
 *   input.kickoff: The screen whose kickoff waits for the turn to end, or null.
 *   input.kickoffReady: Nothing but the current turn holds the kickoff back.
 *   input.moveHeld: The wizard holds the agent's Continue while pricing loads.
 *
 * Returns:
 *   True while the wizard may still give the agent its next turn.
 */
export function setupTurnFollows(input: {
  kickoff: string | null;
  kickoffReady: boolean;
  moveHeld: boolean;
}): boolean {
  return (input.kickoff !== null && input.kickoffReady) || input.moveHeld;
}

/** An automatic turn the panel sent, until the agent finishes it. */
export interface AutoTurn {
  id: number;
  /** The agent started on it; a send takes a render to show as busy. */
  started: boolean;
}

/**
 * Follow an automatic turn through the agent's busy flag.
 *
 * Args:
 *   turn: The turn in flight, or null.
 *   busy: The agent is running or waiting on a turn.
 *
 * Returns:
 *   The turn still in flight, and the id of the one that just ended.
 */
export function trackAutoTurn(
  turn: AutoTurn | null,
  busy: boolean,
): { turn: AutoTurn | null; ended: number | null } {
  if (!turn) return { turn: null, ended: null };
  if (busy) return { turn: turn.started ? turn : { ...turn, started: true }, ended: null };
  return turn.started ? { turn: null, ended: turn.id } : { turn, ended: null };
}
