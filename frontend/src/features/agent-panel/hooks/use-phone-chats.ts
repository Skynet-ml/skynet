"use client";

import * as React from "react";

import { useCachedResource } from "@/shared/hooks/use-cached-resource";
import { REMOTE_CONTROL_KEY, useRemoteControlUpdates } from "@/shared/hooks/use-remote-control";
import { getRemoteControl, type PhoneChatSettings, type RemoteControlState } from "@/shared/lib/api";
import { parseSourceKey } from "@/shared/lib/api-route";
import { isLocalMode } from "@/shared/lib/runtime-env";

const readState = async () => (isLocalMode() ? getRemoteControl() : null);

/**
 * Keep the settings of the chats that a paired phone changed.
 *
 * The Mac app has one pick for all chats. A chat that a phone changed leaves it: it shows the
 * settings that the computer stored, and a pick at the desk then changes only that chat. The hook
 * reads the state again while phone control is on, because not each layout has the chat header.
 *
 * Args:
 *   sessions: The open chats, by local key.
 *   onPlan: Called with a chat and its plan mode when a new change of a phone comes.
 *
 * Returns:
 *   chats: The settings, by local key.
 *   phoneOf: The settings of one chat now, also before the next render.
 *   changePhone: Change a chat's settings at the desk. False when the chat uses the shared pick.
 */
export function usePhoneChats(
  sessions: ReadonlyMap<string, { conversationId: string | null }>,
  onPlan: (key: string, plan: boolean) => void,
) {
  const { data } = useCachedResource<RemoteControlState | null>(REMOTE_CONTROL_KEY, readState);
  useRemoteControlUpdates(data?.enabled === true);
  const stored = data?.chat_settings;
  const [chats, setChats] = React.useState<ReadonlyMap<string, PhoneChatSettings>>(new Map());
  const chatsRef = React.useRef(chats);
  const put = React.useCallback((key: string, settings: PhoneChatSettings) => {
    chatsRef.current = new Map(chatsRef.current).set(key, settings);
    setChats(chatsRef.current);
  }, []);

  React.useEffect(() => {
    if (!stored) return;
    for (const [key, { conversationId }] of sessions) {
      const chat = conversationId ? parseSourceKey(conversationId) : null;
      const settings = chat?.source === "local" ? stored[chat.id] : undefined;
      // Each change counts one time, so a later pick at the desk stays.
      if (!settings || chatsRef.current.get(key)?.change === settings.change) continue;
      put(key, settings);
      onPlan(key, settings.plan);
    }
  }, [stored, sessions, put, onPlan]);

  const phoneOf = React.useCallback((key: string) => chatsRef.current.get(key), []);
  const changePhone = React.useCallback(
    (key: string, patch: Partial<PhoneChatSettings>) => {
      const settings = chatsRef.current.get(key);
      if (settings) put(key, { ...settings, ...patch });
      return Boolean(settings);
    },
    [put],
  );
  return { chats, phoneOf, changePhone };
}
