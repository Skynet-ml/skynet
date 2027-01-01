"use client";

import * as React from "react";

import {
  findLinkedChat,
  openLinkedChat,
  wantLinkedChat,
  watchLinkedChats,
  type ChatTarget,
  type LinkedChat,
} from "@/shared/lib/chat-links";
import { openInApp } from "@/shared/lib/in-app-links";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ChatsCircle } from "@/shared/ui/icons";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/shared/ui/primitives/hover-card";
import { pullMark, StateIcon } from "@/shared/ui/pull-state";
import { SidebarRowStatusMark } from "@/shared/ui/sidebar-row-status-mark";

import { chatHref } from "./file-mentions";

const CHIP =
  "inline-flex max-w-full items-center gap-1 bg-muted px-1 align-bottom text-foreground no-underline";

const STATE = {
  working: { status: "working", label: () => msg("agent.parallel.busy_indicator") },
  waiting: { status: "question", label: () => msg("sidebar.chats.waiting_indicator") },
} as const;

function Card({ chat }: { chat: LinkedChat }) {
  return (
    <HoverCardContent>
      <p dir="auto" className="line-clamp-2 break-words text-sm font-medium">
        {chat.title}
      </p>
      {chat.project && (
        <p className="truncate text-muted-foreground">
          <bdi>{chat.project}</bdi>
        </p>
      )}
      {chat.branch && (
        <p className="truncate text-muted-foreground">
          <bdi dir="ltr">{chat.branch}</bdi>
        </p>
      )}
      {chat.model && (
        <p className="truncate text-muted-foreground">
          <bdi dir="ltr">{chat.model}</bdi>
        </p>
      )}
      {chat.pull && (
        <p className="flex min-w-0 items-center gap-1.5 text-muted-foreground">
          <StateIcon pull={pullMark(chat.pull.state)} className="size-3.5" />
          <bdi dir="ltr">#{chat.pull.number}</bdi>
          {chat.pull.title && <bdi className="min-w-0 truncate">{chat.pull.title}</bdi>}
        </p>
      )}
    </HoverCardContent>
  );
}

/**
 * A link to another chat: the title that the chat has now, and whether it works or waits for the user.
 * A chat that this computer does not know keeps the written words.
 */
export function ChatLink({
  id,
  native,
  href,
  label,
  rest,
}: ChatTarget & {
  href: string | undefined;
  label: React.ReactNode;
  rest: React.ComponentProps<"a">;
}) {
  // Text, so the same chat gives the same value to React.
  const found = React.useSyncExternalStore(
    watchLinkedChats,
    () => JSON.stringify(findLinkedChat(id)),
    () => "null",
  );
  const chat = React.useMemo(() => JSON.parse(found) as LinkedChat | null, [found]);
  const missing = !chat;
  React.useEffect(() => {
    if (!missing) return;
    const ask = () => wantLinkedChat(id);
    ask();
    // The feature that knows the chats can start after this link.
    return watchLinkedChats(ask);
  }, [missing, id]);
  if (!chat && native)
    return (
      <span className={`${CHIP} text-muted-foreground`} title={msg("chat_link.unknown")}>
        <ChatsCircle aria-hidden className="size-[1em] shrink-0" />
        <span className="min-w-0 truncate">{label}</span>
      </span>
    );
  if (!chat)
    return (
      <a
        {...rest}
        href={href}
        target="_blank"
        rel="noreferrer noopener"
        onClick={(e) => openInApp(e, href)}
      >
        {label}
      </a>
    );
  const state = chat.activity === "idle" ? null : STATE[chat.activity];
  const title = chat.title || label;
  return (
    <HoverCard>
      <HoverCardTrigger asChild>
        <a
          {...rest}
          href={chatHref(id)}
          className={CHIP}
          aria-label={
            chat.title
              ? [formatMsg("chat_link.name", { title: chat.title }), state?.label()]
                  .filter(Boolean)
                  .join(", ")
              : undefined
          }
          onClick={(e) => {
            // A modifier click stays the browser's own.
            if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
            e.preventDefault();
            openLinkedChat(id);
          }}
        >
          <ChatsCircle aria-hidden className="size-[1em] shrink-0" />
          <bdi className="min-w-0 truncate">{title}</bdi>
          {state && <SidebarRowStatusMark status={state.status} label={state.label()} />}
        </a>
      </HoverCardTrigger>
      <Card chat={chat} />
    </HoverCard>
  );
}
