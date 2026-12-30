"use client";

import * as React from "react";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { MessageMarkdown, RawText } from "@/shared/ui/agent/lazy-message-markdown";
import { Button } from "@/shared/ui/primitives/button";
import { ChatText, CheckCircle, GitCommit, XCircle } from "@/shared/ui/icons";
import { text } from "../text";
import type { PullEvent, PullThread } from "../types";
import { WriteBox } from "./parts";

export function Markdown({ body }: { body: string }) {
  return (
    <div dir="auto" className="text-sm leading-relaxed break-words">
      <React.Suspense fallback={<RawText text={body} />}>
        <MessageMarkdown content={body} headingLevelOffset={2} />
      </React.Suspense>
    </div>
  );
}

function Byline({ author, at, did }: { author: string; at: string; did?: string }) {
  return (
    <p className="flex min-w-0 flex-wrap items-baseline gap-x-1.5 text-xs text-muted-foreground">
      <bdi className="font-medium text-foreground">{author}</bdi>
      {did && <span>{did}</span>}
      <span>{formatRelativeTime(at)}</span>
    </p>
  );
}

export function Thread({
  thread,
  onReply,
  onResolve,
}: {
  thread: PullThread;
  onReply: (thread: string, body: string) => void;
  onResolve: (thread: string, resolved: boolean) => void;
}) {
  // A resolved talk stays closed until the user opens it.
  const [open, setOpen] = React.useState(!thread.resolved);
  return (
    <div className="min-w-0 flex-1">
      <div className="flex min-w-0 items-center gap-2 text-xs text-muted-foreground">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="flex min-h-7 min-w-0 flex-1 cursor-pointer items-center gap-2 text-start hover:text-foreground"
        >
          <bdi dir="ltr" className="truncate font-mono text-[11px]">
            {thread.path}
          </bdi>
          {thread.line !== null && (
            <span className="shrink-0">{text("line", { n: thread.line })}</span>
          )}
          {thread.resolved && <span className="shrink-0">{text("resolved")}</span>}
        </button>
        <Button
          type="button"
          variant="ghost"
          size="xs"
          onClick={() => {
            onResolve(thread.id, !thread.resolved);
            setOpen(thread.resolved);
          }}
        >
          {text(thread.resolved ? "unresolve" : "resolve")}
        </Button>
      </div>
      {open && (
        <div className="mt-1 flex flex-col gap-3">
          {thread.comments.map((comment) => (
            <div key={comment.id}>
              <Byline author={comment.author} at={comment.createdAt} />
              <Markdown body={comment.body} />
            </div>
          ))}
          <WriteBox
            hint={text("reply_hint")}
            action={text("reply")}
            onSend={(body) => onReply(thread.id, body)}
          />
        </div>
      )}
    </div>
  );
}

function EventIcon({ event }: { event: PullEvent }) {
  const className = "mt-0.5 size-4 shrink-0 text-muted-foreground";
  if (event.kind === "commit") return <GitCommit aria-hidden className={className} />;
  if (event.kind === "review" && event.verdict === "approve")
    return <CheckCircle aria-hidden className="mt-0.5 size-4 shrink-0 text-[var(--success)]" />;
  if (event.kind === "review" && event.verdict === "request-changes")
    return <XCircle aria-hidden className="mt-0.5 size-4 shrink-0 text-[var(--danger)]" />;
  return <ChatText aria-hidden className={className} />;
}

export function PullActivity({
  events,
  onReply,
  onResolve,
}: {
  events: PullEvent[];
  onReply: (thread: string, body: string) => void;
  onResolve: (thread: string, resolved: boolean) => void;
}) {
  return (
    <ol className="flex flex-col gap-5">
      {events.map((event) => (
        <li key={event.id} className="flex min-w-0 gap-3">
          <EventIcon event={event} />
          {event.kind === "thread" ? (
            <Thread thread={event} onReply={onReply} onResolve={onResolve} />
          ) : (
            <div className="min-w-0 flex-1">
              <Byline
                author={event.author}
                at={event.createdAt}
                did={
                  event.kind === "review"
                    ? text(`did_${event.verdict}`)
                    : event.kind === "commit"
                      ? text("did_commit")
                      : undefined
                }
              />
              {event.kind === "commit" ? (
                <p dir="auto" className="text-sm break-words">
                  {event.title}
                </p>
              ) : (
                event.body && <Markdown body={event.body} />
              )}
            </div>
          )}
        </li>
      ))}
    </ol>
  );
}
