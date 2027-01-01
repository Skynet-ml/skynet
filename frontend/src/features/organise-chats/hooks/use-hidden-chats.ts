import { useMemo, useSyncExternalStore } from "react";
import { engineHasChats, knownEngineChats, onEngineChats } from "@/features/local-engine/chats";
import type { ChatSummary } from "@/features/local-engine/types";
import { webPicked } from "@/shared/lib/api";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { hiddenChatIds } from "../hidden-chats";
import { useChatListSettings } from "./use-chat-list-settings";

const NO_CHATS: readonly ChatSummary[] = [];

/** The chats that the hidden tags take out of a list. `active` is true while the list shows. */
export function useHiddenChats(active: boolean): ReadonlySet<string> {
  const engineOn = useSyncExternalStore(onEngineChats, engineHasChats, () => false);
  const known = useSyncExternalStore(onEngineChats, knownEngineChats, () => NO_CHATS);
  const on = isLocalMode() && !webPicked() && engineOn;
  const { settings } = useChatListSettings(on && active);
  return useMemo(() => hiddenChatIds(on ? known : NO_CHATS, settings), [on, known, settings]);
}
