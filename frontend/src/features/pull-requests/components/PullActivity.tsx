"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { linkedRemark } from "@/shared/lib/pull-links";
import { cn } from "@/shared/lib/utils";
import { Reactions } from "@/shared/ui/item-reactions";
import { Button } from "@/shared/ui/primitives/button";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { ChatText, CheckCircle, GitCommit, PencilSimple, XCircle } from "@/shared/ui/icons";
import { Byline, IconAction, Markdown, WriteBox } from "@/shared/ui/repo-item";
import { text } from "../text";
import type { PullActions, PullComment, PullEvent, PullThread } from "../types";

/** What the user can do with a comment, here and beside the code. An absent one is not allowed. */
export interface TalkActions {
  onReply?: (thread: string, body: string) => Promise<boolean>;
  onResolve?: (thread: string, resolved: boolean) => void;
  onReact?: PullActions["react"];
  onEdit?: PullActions["editComment"];
}

function EditComment({
  body,
  onSave,
  onClose,
}: {
  body: string;
  onSave: (body: string) => Promise<boolean>;
  onClose: () => void;
}) {
  const [draft, setDraft] = React.useState(body);
  const [saving, setSaving] = React.useState(false);
  const save = async () => {
    setSaving(true);
    // The text stays here when the host does not take it.
    if (await onSave(draft.trim())) onClose();
    else setSaving(false);
  };
  return (
    <div
      className="mt-1 flex flex-col gap-2"
      onKeyDown={(event) => event.key === "Escape" && onClose()}
    >
      <Textarea
        dir="auto"
        autoFocus
        rows={4}
        aria-label={text("edit_comment")}
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
      />
      <div className="flex justify-end gap-2">
        <Button type="button" size="sm" variant="ghost" onClick={onClose}>
          {text("cancel")}
        </Button>
        <Button type="button" size="sm" disabled={saving || !draft.trim()} onClick={save}>
          {msg("issues.save")}
        </Button>
      </div>
    </div>
  );
}

function Comment({
  comment,
  did,
  linked,
  onReact,
  onEdit,
}: Pick<TalkActions, "onReact" | "onEdit"> & {
  comment: PullComment;
  did?: string;
  /** The link that opened the pull request names this comment. */
  linked: boolean;
}) {
  const [editing, setEditing] = React.useState(false);
  const box = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    if (linked) box.current?.scrollIntoView({ block: "center" });
  }, [linked]);
  return (
    <div
      ref={box}
      data-linked={linked || undefined}
      className={cn("min-w-0 flex-1", linked && "bg-primary/5 outline-2 outline-offset-4 outline-primary/40")}
    >
      <div className="flex items-start justify-between gap-2">
        <Byline author={comment.author} at={comment.createdAt} did={did} />
        {onEdit && comment.editAs && (
          <IconAction
            label={text("edit_comment")}
            icon={PencilSimple}
            aria-pressed={editing}
            onClick={() => setEditing(!editing)}
          />
        )}
      </div>
      {editing && onEdit ? (
        <EditComment
          body={comment.body}
          onSave={(body) => onEdit(comment, body)}
          onClose={() => setEditing(false)}
        />
      ) : (
        comment.body && <Markdown body={comment.body} />
      )}
      <Reactions
        reactions={comment.reactions}
        onReact={onReact && ((content, on) => onReact(comment.id, content, on))}
      />
    </div>
  );
}

export function Thread({
  thread,
  linked = null,
  onReply,
  onResolve,
  onReact,
  onEdit,
}: TalkActions & {
  thread: PullThread;
  /** The comment that the link names. */
  linked?: string | null;
}) {
  // A resolved talk stays closed until the user opens it.
  const [open, setOpen] = React.useState(!thread.resolved);
  const holds = thread.comments.some(({ id }) => id === linked);
  React.useEffect(() => {
    if (holds) setOpen(true);
  }, [holds]);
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
        {onResolve && (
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
        )}
      </div>
      {open && (
        <div className="mt-1 flex flex-col gap-3">
          {thread.comments.map((comment) => (
            <Comment
              key={comment.id}
              comment={comment}
              linked={comment.id === linked}
              onReact={onReact}
              onEdit={onEdit}
            />
          ))}
          {onReply && (
            <WriteBox
              hint={text("reply_hint")}
              action={text("reply")}
              onSend={(body) => onReply(thread.id, body)}
            />
          )}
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
  anchor,
  onMissing,
  ...talk
}: TalkActions & {
  events: PullEvent[];
  /** The comment that the link names. */
  anchor: string | null;
  /** Reads the pull request again, because the comment can be newer. */
  onMissing: () => Promise<void>;
}) {
  const linked =
    anchor &&
    linkedRemark(
      anchor,
      events.filter((event) => event.kind === "comment" || event.kind === "review"),
      events.flatMap((event) => (event.kind === "thread" ? event.comments : [])),
    );
  const asked = React.useRef<string | null>(null);
  const [missing, setMissing] = React.useState<string | null>(null);
  const read = React.useRef(onMissing);
  React.useEffect(() => {
    read.current = onMissing;
  });
  React.useEffect(() => {
    if (!anchor || linked || asked.current === anchor) return;
    asked.current = anchor;
    void read.current().then(() => asked.current === anchor && setMissing(anchor));
  }, [anchor, linked]);
  return (
    <>
      {anchor && !linked && missing === anchor && (
        <p role="status" className="text-sm text-muted-foreground">
          {text("linked_missing")}
        </p>
      )}
      <ol className="flex flex-col gap-5">
        {events.map((event) => (
          <li key={event.id} className="flex min-w-0 gap-3">
            <EventIcon event={event} />
            {event.kind === "thread" ? (
              <Thread thread={event} linked={linked} {...talk} />
            ) : event.kind === "commit" ? (
              <div className="min-w-0 flex-1">
                <Byline
                  author={event.author}
                  at={event.createdAt}
                  did={text("did_commit")}
                />
                <p dir="auto" className="text-sm break-words">
                  {event.title}
                </p>
              </div>
            ) : (
              <Comment
                comment={event}
                linked={event.id === linked}
                did={event.kind === "review" ? text(`did_${event.verdict}`) : undefined}
                onReact={talk.onReact}
                onEdit={talk.onEdit}
              />
            )}
          </li>
        ))}
      </ol>
    </>
  );
}
