"use client";

import { useRouter } from "next/navigation";
import * as React from "react";
import { toast } from "react-toastify";

import { followEngineChats, knownEngineChats, onEngineChats } from "@/features/local-engine/chats";
import { readDevicePrefs } from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";
import { pullBase } from "@/shared/lib/pull-links";
import { useIssue } from "../hooks/use-issue";
import { startIssueChat } from "../lib/start-chat";
import type { IssueSummary } from "../types";
import { IssueView } from "./IssueView";

const NO_CHATS: ReturnType<typeof knownEngineChats> = [];

/** One issue with its data and its actions. Give it a key per issue. */
export function OpenIssue({
  id,
  row,
  onBack,
}: {
  id: string;
  /** What the list knows, until the issue itself comes. */
  row?: IssueSummary;
  onBack?: () => void;
}) {
  const router = useRouter();
  const { detail, load, actions } = useIssue(id);
  const known = React.useSyncExternalStore(onEngineChats, knownEngineChats, () => NO_CHATS);
  React.useEffect(followEngineChats, []);
  const chats = known.filter((chat) => !chat.archived && !chat.sideChat);

  return (
    <IssueView
      issue={detail?.issue ?? row ?? null}
      detail={detail}
      load={load}
      chats={chats}
      onBack={onBack}
      actions={{
        ...actions,
        startChat: () => {
          if (!detail) return;
          void startIssueChat(detail.issue, detail.folder).then((opened) => {
            if (!opened) toast.info(msg("issues.draft_waits"));
          });
        },
        openChat: (chat) => router.push(`/chat?chat=${encodeURIComponent(chat)}`),
        openPull: (pull) => {
          // The pull requests page reads only GitHub.
          if (pullBase(pull)?.startsWith("https://github.com/") && readDevicePrefs().pullLinksInApp)
            router.push(`/pull-requests?pull=${encodeURIComponent(pull)}`);
          else window.open(pull, "_blank", "noopener,noreferrer");
        },
      }}
    />
  );
}
