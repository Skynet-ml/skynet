"use client";

import * as React from "react";

import { engineCall, keepEngineWatch, useEngineRead } from "@/features/local-engine";
import { isKnownEngineChat, onEngineChats } from "@/features/local-engine/chats";
import type { IssuesApi, LinkedIssue } from "@/features/local-engine/types";
import { onIssue } from "../lib/changes";
import type { IssueState } from "../types";
import { ChatIssueLinks } from "./ChatIssueLinks";

type States = Awaited<ReturnType<IssuesApi["states"]>>;

/** The tracker counts each read, and a change made in Skynet shows at once. */
const STATES_EVERY_MS = 5 * 60_000;

/** The issues linked to a chat of the local engine. Shows nothing for any other chat. */
export function ChatIssues({
  chat,
  onOpen,
}: {
  chat: string | null;
  onOpen: (issue: string) => void;
}) {
  const known = React.useSyncExternalStore(
    onEngineChats,
    () => isKnownEngineChat(chat),
    () => false,
  );
  return known && chat ? <Linked key={chat} chat={chat} onOpen={onOpen} /> : null;
}

function Linked({ chat, onOpen }: { chat: string; onOpen: (issue: string) => void }) {
  const [links, setLinks] = React.useState<readonly LinkedIssue[]>([]);
  const [changed, setChanged] = React.useState<Readonly<Record<string, IssueState>>>({});
  React.useEffect(
    // A lost connection opens again by itself. Until then the last links stay.
    () => keepEngineWatch<readonly LinkedIssue[]>("issues", "watchLinks", [chat], setLinks, () => {}),
    [chat],
  );
  React.useEffect(
    () => onIssue(({ id, state }) => setChanged((last) => ({ ...last, [id]: state }))),
    [],
  );

  const ids = JSON.stringify(links.map(({ id }) => id));
  const read = React.useCallback(async (): Promise<States> => {
    const wanted = JSON.parse(ids) as string[];
    const states = wanted.length ? await engineCall<States>("issues", "states", wanted) : [];
    setChanged({});
    return states;
  }, [ids]);
  const { data } = useEngineRead(read, STATES_EVERY_MS);

  return (
    <ChatIssueLinks
      onOpen={onOpen}
      issues={links.map(({ id, key, title }) => ({
        id,
        key,
        title,
        state: changed[id] ?? data?.find((one) => one.id === id)?.state ?? null,
      }))}
    />
  );
}
