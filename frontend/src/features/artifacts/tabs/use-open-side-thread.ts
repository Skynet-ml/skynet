"use client";

import { useRouter } from "next/navigation";

import { isKnownEngineChat } from "@/features/local-engine/chats";
import { requestSideChat } from "@/features/side-chats";
import { readDevicePrefs, type DevicePrefs } from "@/shared/lib/device-prefs";
import { chatHref } from "@/shared/ui/agent/file-mentions";

import { openPaneTab } from "./registry";
import { useTakesSideChats } from "./side-chats-tab";

type Target = DevicePrefs["sideChatTarget"];

/** Where a side chat or an agent's chat opens. A modified click takes the place that the setting does not. */
export function sideThreadTarget(preference: Target, alternate: boolean, panel: boolean): Target {
  if (!panel) return "main";
  if (!alternate) return preference;
  return preference === "main" ? "panel" : "main";
}

/** Opens a side chat or an agent's chat of `chatId`, where the user's setting says. */
export function useOpenSideThread(
  chatId: string | null | undefined,
): (id: string, alternate?: boolean) => void {
  const router = useRouter();
  const panel = useTakesSideChats(chatId);
  return (id, alternate = false) => {
    if (
      chatId &&
      isKnownEngineChat(id) &&
      sideThreadTarget(readDevicePrefs().sideChatTarget, alternate, panel) === "panel" &&
      openPaneTab({ kind: "side-chats", ref: null, preview: false })
    )
      requestSideChat({ chatId, kind: "open", id });
    else router.push(chatHref(id));
  };
}
