"use client";

import * as React from "react";
import { ChatText, Clock, DeviceMobile, type Icon, ListChecks } from "@/shared/ui/icons";

import { cn } from "@/shared/lib/utils";
import { formatMsg, msg } from "@/shared/lib/messages";
import { CopyButton } from "@/shared/ui/copy-button";
import { ForkButton } from "./fork-button";
import { RewindButton } from "./rewind-button";

import { automaticTurnBody } from "./automatic-turn";

import { CollapsibleMessage } from "./collapsible-message";
import { MessageMarkdown, RawText } from "./lazy-message-markdown";
import { MessageTime } from "./message-actions";
import { PastedTextCard } from "./pasted-text-card";
import type { MediaAttachment } from "./media-attachments";
import { SentAttachments } from "./sent-attachments";
import type { ModelParts } from "./model-parts";
import { typedParts, typedTags } from "./tagged-content";
import type { ModelTag } from "./types";
import { shouldAttachPaste, splitPastes, type SplitMessage } from "./pasted-text";
import { splitLineComments, type LineComment } from "./line-comments";

/** Opens a file in the Changes pane; null where no pane shows the draft. */
export const LineCommentLinkContext = React.createContext<((path: string) => void) | null>(null);

// A sent line comment: its file and line link to the diff, and its text sits below.
function SentLineComment({ comment }: { comment: LineComment }) {
  const open = React.useContext(LineCommentLinkContext);
  const where = `${comment.path}:${comment.line}`;
  return (
    <div className="max-w-full rounded-xl border border-border bg-card px-3 py-2 text-xs">
      <div className="flex items-center gap-1.5 text-muted-foreground">
        <ChatText className="size-3.5 shrink-0" aria-hidden />
        {open ? (
          <button
            type="button"
            dir="ltr"
            onClick={() => open(comment.path)}
            className="min-w-0 cursor-pointer truncate font-mono hover:text-foreground hover:underline"
          >
            {where}
          </button>
        ) : (
          <span dir="ltr" className="min-w-0 truncate font-mono">
            {where}
          </span>
        )}
      </div>
      <p dir="auto" className="mt-1 whitespace-pre-wrap text-foreground">
        {comment.text}
      </p>
    </div>
  );
}

/** Messages sent before cards existed show a long body as a card too. */
function splitSent(content: string): SplitMessage {
  const split = splitPastes(content);
  if (!split.pastes.length && !split.files.length && shouldAttachPaste(content))
    return { text: "", pastes: [content], files: [] };
  return split;
}

/** The line above a user message that a paired phone sent. */
export function FromDevice({ name }: { name: string }) {
  return (
    <p className="mb-1 flex items-center justify-end gap-1.5 text-xs text-muted-foreground">
      <DeviceMobile className="size-3.5 shrink-0" aria-hidden="true" />
      {/* The marks around the name keep its own direction in the middle of the text. */}
      <span className="min-w-0 truncate">
        {formatMsg("agent.phone.from", { name: `\u2068${name}\u2069` })}
      </span>
    </p>
  );
}

interface UserBubbleProps {
  content: string;
  /** Put this message back in the composer; no button without it. */
  onRewind?: () => void;
  /** When the message was sent, in epoch ms. */
  createdAt?: number;
  /** Start a new chat from before this message; no button without it. */
  onFork?: () => void;
  /** Images, video and audio sent with the message. */
  media?: readonly MediaAttachment[];
  /** The models the message tags. */
  modelTags?: readonly ModelTag[];
  /** The loop or schedule that started this turn. */
  scheduled?: { title: string };
}

// The user's turns sit at the end side as bubbles; the agent's answers sit
// at the start side with no bubble. Logical classes mirror both in RTL.
export function UserBubble({
  content,
  onRewind,
  createdAt,
  onFork,
  media,
  modelTags,
  scheduled,
}: UserBubbleProps) {
  const automatic = automaticTurnBody(content);
  // Memoized so the sent file tiles do not parse their text again on every render.
  const parts = React.useMemo(() => {
    const { rest, comments } = splitLineComments(content);
    return { comments, ...splitSent(rest), tags: typedTags(content, modelTags) };
  }, [content, modelTags]);
  if (scheduled) {
    return (
      <AutomaticBubble
        body={content}
        createdAt={createdAt}
        icon={Clock}
        label={formatMsg("chat_schedule.turn", { title: scheduled.title })}
      />
    );
  }
  if (automatic !== null) return <AutomaticBubble body={automatic} createdAt={createdAt} />;
  const { comments, text, pastes, files, tags } = parts;

  return (
    <div className="flex justify-end group/user">
      <div className="flex max-w-[80%] flex-col items-end gap-1.5">
        <SentAttachments media={media} files={files} />
        {pastes.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {pastes.map((paste, i) => (
              <PastedTextCard key={i} text={paste} />
            ))}
          </div>
        )}
        {comments.map((comment, i) => (
          <SentLineComment key={`comment-${i}`} comment={comment} />
        ))}
        {text && (
          // A squared bubble in the app's own color, with a Messages-style tail at
          // the bottom end corner that mirrors in RTL. The bubble has no dir of its own:
          // the tail follows the page, and each part of the text sets its own direction.
          // `!` because the global ::selection rule is unlayered and beats any utility.
          <div
            data-user-message-bubble
            className="relative max-w-full rounded-xl bg-primary-fill text-primary-foreground px-3.5 py-2 text-(length:--chat-font-size,0.875rem) leading-[1.45] selection:bg-primary-foreground/35! selection:text-primary-foreground"
          >
            <CollapsibleMessage>
              <React.Suspense fallback={<RawText text={text} />}>
                <MessageMarkdown content={text} tone="user-message" modelTags={tags} />
              </React.Suspense>
            </CollapsibleMessage>
            <svg
              aria-hidden
              viewBox="0 0 16 20"
              className="pointer-events-none absolute bottom-0 -end-[6px] h-5 w-4 text-primary-fill rtl:-scale-x-100"
            >
              <path
                d="M0 0H10V8C10 13 12 17.5 16 20C10.5 20.5 5 19 1.5 15.5Z"
                fill="currentColor"
              />
            </svg>
          </div>
        )}
        {/* Copy, rewind and the send time show on hover, like the assistant
            reply's actions. */}
        <div
          className={cn(
            "flex items-center gap-0.5 -me-1",
            "opacity-0 group-hover/user:opacity-100 has-[:focus-visible]:opacity-100 transition-opacity",
            // The global coarse-pointer reveal only matches the unnamed
            // `group-hover:` spelling, so touch screens (iPad) need their own.
            "any-pointer-coarse:opacity-100",
          )}
        >
          <div className="flex items-center gap-0.5">
            <CopyButton
              text={content}
              ariaLabel={msg("shared.agent.copy")}
              copiedAriaLabel={msg("shared.agent.copied")}
              autoTooltip
            />
            {onRewind && <RewindButton onRewind={onRewind} />}
            {onFork && <ForkButton onFork={onFork} />}
          </div>
          <MessageTime createdAt={createdAt} />
        </div>
      </div>
    </div>
  );
}

/**
 * A turn the app sent by itself (a failed setup check, a schedule's run): it sits where the
 * user's turns sit, but as an outlined card with an "Automatic" label, and the
 * user cannot edit it.
 */
function AutomaticBubble({
  body,
  createdAt,
  icon: LabelIcon = ListChecks,
  label = msg("shared.agent.automatic"),
}: {
  body: string;
  createdAt?: number;
  icon?: Icon;
  label?: string;
}) {
  return (
    <div className="flex justify-end group/user">
      <div className="flex max-w-[80%] flex-col items-end gap-1.5">
        <div
          data-user-message-bubble
          className="max-w-full rounded-2xl rounded-ee-[4px] border border-dashed border-border bg-muted/40 px-4 py-2.5 text-(length:--chat-font-size,0.875rem) leading-[1.45] text-foreground"
          dir="auto"
        >
          <p className="mb-1 flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
            <LabelIcon className="size-3.5 shrink-0" aria-hidden="true" />
            <span className="min-w-0 truncate">{label}</span>
          </p>
          <CollapsibleMessage>
            <React.Suspense fallback={<RawText text={body} />}>
              <MessageMarkdown content={body} tone="user-message" />
            </React.Suspense>
          </CollapsibleMessage>
        </div>
        <span
          className={cn(
            "opacity-0 group-hover/user:opacity-100 has-[:focus-visible]:opacity-100 transition-opacity",
            "any-pointer-coarse:opacity-100",
          )}
        >
          <MessageTime createdAt={createdAt} />
        </span>
      </div>
    </div>
  );
}
