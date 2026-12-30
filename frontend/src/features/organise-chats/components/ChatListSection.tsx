"use client";

import { useSyncExternalStore } from "react";
import { engineHasChats, onEngineChats } from "@/features/local-engine/chats";
import { msg } from "@/shared/lib/messages";
import { useChatListSettings } from "../hooks/use-chat-list-settings";
import { ChatListSettingsRows } from "./ChatListSettingsRows";

/** The rows with the engine's own settings. There are no rows while the engine is off or cannot answer. */
export function ChatListSection() {
  const engineOn = useSyncExternalStore(onEngineChats, engineHasChats, () => false);
  const { settings, failed, change } = useChatListSettings(engineOn);
  if (!engineOn || (failed && !settings)) return null;
  return (
    <section
      aria-label={msg("organise_chats_settings.title")}
      className="border-t border-border/40"
    >
      <ChatListSettingsRows settings={settings} onChange={change} />
    </section>
  );
}
