import * as React from "react";
import { useRouter } from "next/navigation";

import { useOpenSideThread } from "@/features/artifacts/tabs/use-open-side-thread";
import { engineSummary, knownEngineChat, onEngineChats } from "@/features/local-engine/chats";
import { registerChatSource } from "@/shared/lib/chat-links";
import { modelDisplayName } from "@/shared/lib/model-provider";
import { chatHref } from "@/shared/ui/agent/file-mentions";

import { folderName } from "../lib/worktrees";

/** Give the chat links of the messages their title and state. A side chat of this chat opens beside it. */
export function useLinkedChats(chatId: string | null): void {
  const router = useRouter();
  const openBeside = useOpenSideThread(chatId);
  const open = React.useEffectEvent((id: string) => {
    const chat = knownEngineChat(id);
    if (chat?.sideChat && chat.parentId === chatId) openBeside(id);
    else router.push(chatHref(id));
  });
  React.useEffect(
    () =>
      registerChatSource({
        find: (id) => {
          const chat = knownEngineChat(id);
          return chat
            ? {
                title: chat.title,
                activity: engineSummary(chat).activity ?? "idle",
                project: folderName(chat.folder),
                branch: chat.branch,
                model: modelDisplayName(chat.model.model),
                pull: chat.pull ?? null,
              }
            : null;
        },
        watch: onEngineChats,
        open: (id) => open(id),
      }),
    [],
  );
}
