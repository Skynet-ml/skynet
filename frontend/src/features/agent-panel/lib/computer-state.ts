/*
 * The chat's link to computer use in the Mac app. The desktop main process
 * owns the grants and the driver; the chat shows its access cards and the
 * "using" bar, and sends the user's answers. In a web browser there is no bridge.
 */

/** How much the agent may do in one app: browsers only look, terminals and IDEs only click. */
export type ComputerTier = "read" | "click" | "full";

/** One app in an access card. */
export interface ComputerApp {
  name: string;
  bundleId: string;
  tier: ComputerTier;
  icon?: string;
}

/** What a card asks for: some apps, the whole screen, or the clipboard. */
export type ComputerAccessKind = "apps" | "screen" | "clipboard";

/** An access card that waits for the user. */
export interface ComputerRequest {
  id: string;
  chat: string;
  kind: ComputerAccessKind;
  reason: string;
  apps: ComputerApp[];
}

/** What the agent controls now: one app, or the whole screen when `screen` is set. */
export interface ComputerUsing {
  chat: string;
  name: string;
  bundleId: string;
  screen?: boolean;
}

/** The open access cards, what the agent controls now, and whether any chat has access at all. */
export interface ComputerState {
  pending: ComputerRequest[];
  using: ComputerUsing | null;
  access: boolean;
}

/** The Mac preload bridge for computer use (`desktop/src/preload`). */
export interface ComputerBridge {
  state: () => Promise<unknown>;
  respond: (id: string, allow: boolean) => Promise<boolean>;
  stop: () => Promise<boolean>;
  onChanged: (listener: (state: unknown) => void) => () => void;
  // An old desktop app has none of these calls; its access ends with Stop.
  turnStarted?: (chat: string) => Promise<unknown>;
  turnEnded?: (chat: string, started?: boolean) => Promise<boolean>;
  chatEnded?: (chat: string) => Promise<boolean>;
}

export const EMPTY_COMPUTER: ComputerState = { pending: [], using: null, access: false };

const TIERS: readonly ComputerTier[] = ["read", "click", "full"];
const KINDS: readonly ComputerAccessKind[] = ["apps", "screen", "clipboard"];

/**
 * Return the Mac preload bridge for computer use.
 *
 * Returns:
 *   The bridge, or null in a web browser and in a desktop app without computer use.
 */
export function computerBridge(): ComputerBridge | null {
  if (typeof window === "undefined") return null;
  const desktop = (window as unknown as { skynetDesktop?: { computer?: ComputerBridge } })
    .skynetDesktop;
  return desktop?.computer ?? null;
}

/**
 * Tell the desktop app that the server started a turn that the user sent, so an old stop of the agent
 * browser ends. Call it when the server starts the turn, not at the send: a stopped background turn
 * can still run until then.
 *
 * Args:
 *   chat: The chat's id.
 */
export function startComputerTurn(chat: string): void {
  void computerBridge()?.turnStarted?.(chat).catch(() => {});
}

/**
 * Tell the desktop app that a chat's turn ended: its full-screen control and clipboard access end,
 * and so does the user's stop of the agent browser when the server started the turn.
 *
 * Args:
 *   chat: The chat's id; null for a chat that has none yet.
 *   started: Whether the server started the turn. If not, the turn before it can still run.
 */
export function endComputerTurn(chat: string | null | undefined, started: boolean): void {
  if (chat) void computerBridge()?.turnEnded?.(chat, started).catch(() => {});
}

/**
 * Tell the desktop app that a chat's agent works, or stopped to work, for its "keep awake" setting.
 *
 * Args:
 *   chat: The chat's id.
 *   working: False also while the turn waits for the user.
 */
export function reportWorkingChat(chat: string, working: boolean): void {
  if (typeof window === "undefined") return;
  type Desktop = {
    phoneControl?: { setWorking?: (chat: string, working: boolean) => Promise<void> };
  };
  const desktop = (window as unknown as { skynetDesktop?: Desktop }).skynetDesktop;
  void desktop?.phoneControl?.setWorking?.(chat, working).catch(() => {});
}

/**
 * Tell the desktop app that a chat closed or is deleted: all its computer access ends.
 *
 * Args:
 *   chat: The chat's id.
 */
export function endComputerChat(chat: string): void {
  void computerBridge()?.chatEnded?.(chat).catch(() => {});
}

/**
 * Read one app of an access card.
 *
 * Args:
 *   raw: The value from the bridge.
 *
 * Returns:
 *   The app, or null for a value that is not one.
 */
function parseApp(raw: unknown): ComputerApp | null {
  if (!raw || typeof raw !== "object") return null;
  const app = raw as Record<string, unknown>;
  if (typeof app.name !== "string" || !app.name) return null;
  // An unknown tier falls to the narrowest one, so a bad value never widens control.
  const tier = TIERS.includes(app.tier as ComputerTier) ? (app.tier as ComputerTier) : "read";
  const icon =
    typeof app.icon === "string" && app.icon.startsWith("data:image/") ? app.icon : undefined;
  return {
    name: app.name,
    bundleId: typeof app.bundleId === "string" ? app.bundleId : "",
    tier,
    ...(icon ? { icon } : {}),
  };
}

/**
 * Read the state that the desktop app sends, and drop anything malformed.
 *
 * Args:
 *   raw: The value from the bridge.
 *
 * Returns:
 *   The state; an empty state for a value that is not one.
 */
export function parseComputerState(raw: unknown): ComputerState {
  if (!raw || typeof raw !== "object") return EMPTY_COMPUTER;
  const value = raw as Record<string, unknown>;
  const pending: ComputerRequest[] = [];
  for (const item of Array.isArray(value.pending) ? value.pending : []) {
    if (!item || typeof item !== "object") continue;
    const card = item as Record<string, unknown>;
    if (typeof card.id !== "string" || !card.id || typeof card.chat !== "string") continue;
    // An old desktop app sends no kind; its cards are always app cards.
    const kind = card.kind === undefined ? "apps" : card.kind;
    if (!KINDS.includes(kind as ComputerAccessKind)) continue;
    const apps = (Array.isArray(card.apps) ? card.apps : [])
      .map(parseApp)
      .filter((app) => app !== null);
    if (kind === "apps" && !apps.length) continue;
    pending.push({
      id: card.id,
      chat: card.chat,
      kind: kind as ComputerAccessKind,
      reason: typeof card.reason === "string" ? card.reason : "",
      apps,
    });
  }
  const rawUsing = value.using as Record<string, unknown> | null | undefined;
  const using: ComputerUsing | null =
    rawUsing &&
    typeof rawUsing === "object" &&
    typeof rawUsing.chat === "string" &&
    typeof rawUsing.name === "string"
      ? {
          chat: rawUsing.chat,
          name: rawUsing.name,
          bundleId: typeof rawUsing.bundleId === "string" ? rawUsing.bundleId : "",
          ...(rawUsing.screen === true ? { screen: true } : {}),
        }
      : null;
  // An old desktop app sends no access flag; what it uses now is all it tells.
  return { pending, using, access: value.access === true || using !== null };
}

/**
 * Pick the part of the state that belongs to one chat.
 *
 * Args:
 *   state: The whole state.
 *   chat: The chat's id; empty for a chat with no id yet.
 *
 * Returns:
 *   That chat's access cards and the app it uses now. `access` stays for all chats, so Stop shows in each.
 */
export function chatComputer(state: ComputerState, chat: string): ComputerState {
  if (!chat) return { ...EMPTY_COMPUTER, access: state.access };
  return {
    pending: state.pending.filter((card) => card.chat === chat),
    using: state.using?.chat === chat ? state.using : null,
    access: state.access,
  };
}
