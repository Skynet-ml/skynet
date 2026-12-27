/**
 * The chat's permission modes, after T3 Code's runtime modes
 * (apps/web/src/components/chat/runtimeModeConfig.ts). One mode drives the
 * local CLI's own approvals and the approvals of Skynet's tools. The request
 * still sends it as `trust_mode`.
 */
import { msg } from "@/shared/lib/messages";

/** Permission mode — how much the agent must ask before acting (T3 Code's runtime modes). */
export type ChatMode = "supervised" | "auto_accept_edits" | "auto" | "full_access";

/** The modes from strict to free, in the order the permissions button steps through them. */
export const CHAT_MODES: readonly ChatMode[] = ["supervised", "auto_accept_edits", "auto", "full_access"];

const DEFAULT_CHAT_MODE: ChatMode = "supervised";

/** The modes a chat offers, of those its CLI has; Auto only when something can review its calls. */
export function availableChatModes(
  autoReview: boolean,
  modes: readonly ChatMode[] = CHAT_MODES,
): readonly ChatMode[] {
  return autoReview ? modes : modes.filter((mode) => mode !== "auto");
}

/** The mode a chat really runs in: Auto with no review asks the user, as Supervised does. */
export function effectiveChatMode(mode: ChatMode, autoReview: boolean): ChatMode {
  return mode === "auto" && !autoReview ? "supervised" : mode;
}

/** The three trust modes before SKY-1293; a saved pref or an intake answer may still carry one. */
export type LegacyTrustMode = "ask" | "auto_safe" | "yolo";

export const LEGACY_CHAT_MODES: Record<LegacyTrustMode, ChatMode> = {
  ask: "supervised",
  auto_safe: "auto",
  yolo: "full_access",
};

/** The mode a saved value names: a current mode or a legacy trust mode, else null. */
export function knownChatMode(value: unknown): ChatMode | null {
  if (typeof value !== "string") return null;
  if ((CHAT_MODES as readonly string[]).includes(value)) return value as ChatMode;
  return Object.hasOwn(LEGACY_CHAT_MODES, value) ? LEGACY_CHAT_MODES[value as LegacyTrustMode] : null;
}

/** The mode a saved value names: a current mode, a legacy trust mode, else Supervised. */
export function normalizeChatMode(value: unknown): ChatMode {
  return knownChatMode(value) ?? DEFAULT_CHAT_MODE;
}

/** The mode a turn runs: `mode` when the CLI has it, else the CLI's strictest (as T3 Code does). */
export function supportedChatMode(mode: ChatMode, modes: readonly ChatMode[]): ChatMode {
  return modes.includes(mode) ? mode : (modes[0] ?? DEFAULT_CHAT_MODE);
}

// Thunks, not strings: `msg()` reads a catalog that is empty at module-eval on
// the server, so an eager read would freeze the raw key and mismatch on hydrate.
export const CHAT_MODE_LABEL: Record<ChatMode, () => string> = {
  supervised: () => msg("agent.mode.supervised.label"),
  auto_accept_edits: () => msg("agent.mode.auto_accept_edits.label"),
  auto: () => msg("agent.mode.auto.label"),
  full_access: () => msg("agent.mode.full_access.label"),
};

export const CHAT_MODE_DESCRIPTION: Record<ChatMode, () => string> = {
  supervised: () => msg("agent.mode.supervised.description"),
  auto_accept_edits: () => msg("agent.mode.auto_accept_edits.description"),
  auto: () => msg("agent.mode.auto.description"),
  full_access: () => msg("agent.mode.full_access.description"),
};

// Per-theme tokens, one hue for each mode, defined in both themes in globals.css.
export const CHAT_MODE_HUE: Record<ChatMode, string> = {
  supervised: "var(--mode-supervised)",
  auto_accept_edits: "var(--mode-auto-accept-edits)",
  auto: "var(--mode-auto)",
  full_access: "var(--mode-full-access)",
};
