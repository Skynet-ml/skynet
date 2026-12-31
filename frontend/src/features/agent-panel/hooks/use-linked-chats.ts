import * as React from "react";
import { useRouter } from "next/navigation";

import { useOpenSideThread } from "@/features/artifacts/tabs/use-open-side-thread";
import {
  engineSummary,
  knownEngineChat,
  linkTitle,
  onEngineChats,
  onLinkTitles,
  wantLinkTitle,
} from "@/features/local-engine/chats";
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
          if (chat)
            return {
              title: chat.title,
              activity: engineSummary(chat).activity ?? "idle",
              project: folderName(chat.folder),
              branch: chat.branch,
              model: modelDisplayName(chat.model.model),
              pull: chat.pull ?? null,
            };
          const link = linkTitle(id);
          return link
            ? {
                title: link.title,
                activity: "idle",
                project: folderName(link.folder),
                branch: null,
                model: "",
                pull: null,
              }
            : null;
        },
        want: wantLinkTitle,
        watch: (changed) => {
          const stops = [onEngineChats(changed), onLinkTitles(changed)];
          return () => stops.forEach((stop) => stop());
        },
        open: (id) => open(id),
      }),
    [],
  );
}
