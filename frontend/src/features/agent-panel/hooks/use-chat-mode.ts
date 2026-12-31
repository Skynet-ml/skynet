"use client";

import * as React from "react";
import { knownEngineChat, onEngineChats } from "@/features/local-engine/chats";
import { clampMode, useAllowedModes, type ManagedPolicy } from "@/features/managed-policy";
import { useProjectRules } from "@/features/local-runtime";
import { useUserPrefs } from "@/features/settings";

import { CHAT_MODES, normalizeChatMode } from "@/shared/lib/chat-mode";
import { PERMISSION_MODES } from "../lib/engine-turn-input";
import type { ChatMode } from "../lib/types";
import type { PermissionMode } from "@/features/local-engine/types";

const noChats = () => () => {};
/** Skynet's name of an engine mode. */
export const chatModeFrom = (engineMode: PermissionMode | undefined): ChatMode | null =>
  CHAT_MODES.find((mode) => PERMISSION_MODES[mode] === engineMode) ?? null;
const chatModeOf = (chatId: string | null) => chatModeFrom(chatId ? knownEngineChat(chatId)?.permissionMode : undefined);
const stricter = (a: ChatMode, b: ChatMode) => (CHAT_MODES.indexOf(a) < CHAT_MODES.indexOf(b) ? a : b);

/**
 * The chat's permission mode, kept in the user's prefs; a legacy trust mode reads as its new mode.
 * A policy of the organization can limit the mode, or choose the one that new chats start in; the user's
 * own pick stays saved. With a chosen mode, a chat that exists has its own mode, so the choice does not
 * change it, and its pick does not become the mode of other chats. A project with a mode of its own does the same.
 */
export function useChatMode(chatId: string | null = null, folder: string | null = null): {
  mode: ChatMode;
  setMode: (m: ChatMode) => void;
  /** The modes that the organization allows. */
  allowed: readonly ChatMode[];
  /** Who limits the modes, or null. */
  policy: ManagedPolicy | null;
  /** The project's own mode is not known yet, so the shown mode can be too free. */
  pending: boolean;
  /** The project has a mode of its own, so `mode` is not the user's general one. */
  ofProject: boolean;
} {
  const { prefs, setPref } = useUserPrefs();
  const own = React.useSyncExternalStore(chatId ? onEngineChats : noChats, () => chatModeOf(chatId), () => null);
  const { allowed, policy, locked } = useAllowedModes(own !== null);
  const [picks, setPicks] = React.useState<Readonly<Record<string, ChatMode>>>({});
  const { state, pending } = useProjectRules(locked ? null : folder);
  const projectMode = state?.own.includes("permissionMode") ? chatModeFrom(state.rules.permissionMode) : null;
  // The pick of the new chat on screen, which has no id yet. The next new chat starts without it.
  const [draft, setDraft] = React.useState<{ folder: string | null; mode: ChatMode } | null>(null);
  const [before, setBefore] = React.useState(chatId);
  if (before !== chatId) {
    setBefore(chatId);
    if (chatId === null) setDraft(null);
  }
  const draftMode = draft?.folder === folder ? draft.mode : null;
  const ownChat = projectMode !== null || (locked && own !== null) ? chatId : null;
  // Until the engine tells the mode of a chat, it gets the stricter one of those it can have.
  const start = projectMode && (chatId && draftMode ? stricter(draftMode, projectMode) : (draftMode ?? projectMode));
  const ofProject = projectMode !== null;
  const mode = clampMode(
    (ownChat && picks[ownChat]) || (ownChat && own) || start || normalizeChatMode(prefs.agentTrustMode),
    allowed,
  );
  const setMode = React.useCallback(
    (m: ChatMode) => {
      if (ownChat) setPicks((all) => ({ ...all, [ownChat]: m }));
      else if (ofProject) setDraft({ folder, mode: m });
      // The control itself shows the new mode, so a "saved" toast is noise.
      else setPref("agentTrustMode", m, { quiet: true });
    },
    [setPref, setDraft, ownChat, ofProject, folder],
  );
  return { mode, setMode, allowed, policy, pending, ofProject };
}
