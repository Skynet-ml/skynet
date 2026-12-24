"use client";

import * as React from "react";
import dynamic from "next/dynamic";
import { ChatText, Clock, type Icon, ListChecks, PencilSimple } from "@/shared/ui/icons";

import { cn } from "@/shared/lib/utils";
import { readDevicePrefs } from "@/shared/lib/device-prefs";
import { formatMsg, msg } from "@/shared/lib/messages";
import { Button } from "@/shared/ui/primitives/button";
import { CopyButton } from "@/shared/ui/copy-button";
import { ForkButton } from "./fork-button";

import { automaticTurnBody } from "./automatic-turn";
import { TEXTAREA_SURFACE_CLASS } from "@/shared/ui/primitives/textarea";
import { RichMarkdownEditor } from "./rich-markdown/editor";
import { enterIsEditing } from "./rich-markdown/rules";

import { CollapsibleMessage } from "./collapsible-message";
import { MessageTime } from "./message-actions";
import { PastedTextCard } from "./pasted-text-card";
import { TileRow, type MediaAttachment } from "./media-attachments";
import { FileTile } from "./file-tiles";
import { SentAttachments } from "./sent-attachments";
import type { ModelParts } from "./model-parts";
import { typedParts, typedTags } from "./tagged-content";
import type { ModelTag } from "./types";
import { joinPastes, shouldAttachPaste, splitPastes, type SplitMessage } from "./pasted-text";
import { joinLineComments, splitLineComments, type LineComment } from "./line-comments";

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

// What the user types renders as markdown too, lazily like the agent's
// replies, so the parser stays out of the first-load chunk.
const MessageMarkdown = dynamic(() => import("./message-markdown").then((m) => m.MessageMarkdown), {
  ssr: false,
});

/** Square button styles for the edit-and-resend row under a user message. */
const USER_BUBBLE_EDIT_CANCEL_CLASS =
  "text-[0.75rem] font-medium text-foreground/80 hover:text-foreground bg-card border border-border hover:bg-muted px-3.5 py-1.5 rounded-md transition-all duration-150 cursor-pointer active:scale-[0.98] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/25 focus-visible:ring-offset-1";
const USER_BUBBLE_EDIT_SEND_CLASS =
  "text-[0.75rem] font-medium text-primary-foreground bg-primary-fill hover:bg-primary-hover px-4 py-1.5 rounded-md transition-all duration-150 cursor-pointer active:scale-[0.98] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40 focus-visible:ring-offset-1 disabled:opacity-40 disabled:cursor-not-allowed disabled:active:scale-100";

interface UserBubbleProps {
  content: string;
  onEdit?: () => void;
  editable?: boolean;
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
  onEdit,
  editable = true,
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
          // the bottom end corner that mirrors in RTL.
          // `!` because the global ::selection rule is unlayered and beats any utility.
          <div
            data-user-message-bubble
            className="relative max-w-full rounded-xl bg-primary-fill text-primary-foreground px-3.5 py-2 text-(length:--chat-font-size,0.875rem) leading-[1.45] selection:bg-primary-foreground/35! selection:text-primary-foreground"
            dir="auto"
          >
            <CollapsibleMessage>
              <React.Suspense fallback={<span className="whitespace-pre-wrap">{text}</span>}>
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
        {/* Copy, edit and the send time show on hover, like the assistant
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
            {editable && onEdit && (
              <Button
                variant="ghost"
                size="icon-xs"
                onClick={onEdit}
                aria-label={msg("shared.agent.edit_and_resend")}
              >
                <PencilSimple className="size-3.5" />
              </Button>
            )}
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
            <React.Suspense fallback={<span className="whitespace-pre-wrap">{body}</span>}>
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

interface UserBubbleEditorProps {
  value: string;
  /** The models that `value` tags, with their places in it. */
  tags?: readonly ModelTag[];
  /** The places in `value` that the user did not write. */
  parts?: ModelParts;
  onChange: (v: string, tags: readonly ModelTag[], parts: ModelParts) => void;
  onSubmit: () => void;
  onCancel: () => void;
  disabled?: boolean;
}

export function UserBubbleEditor({
  value,
  tags,
  parts,
  onChange,
  onSubmit,
  onCancel,
  disabled,
}: UserBubbleEditorProps) {
  // Line comments stay on the message while the user edits its text.
  const { rest, comments } = splitLineComments(value);
  const draft = splitPastes(rest);
  const draftTags = React.useMemo(() => typedTags(value, tags), [value, tags]);
  // The typed text comes first in the message, so its places are the same in both.
  const draftParts = React.useMemo(() => typedParts(value, parts), [value, parts]);
  const change = (next: SplitMessage, nextTags = draftTags, nextParts = draftParts) =>
    onChange(joinLineComments(joinPastes(next), comments), nextTags, nextParts);

  return (
    <div className="flex justify-end">
      <div className="max-w-[80%] w-full space-y-2">
        {draft.files.length > 0 && (
          <div className="flex pt-2.5">
            <TileRow>
              {draft.files.map((file, i) => (
                <FileTile
                  key={`file-${i}`}
                  name={file.name}
                  text={file.text}
                  onRemove={() =>
                    change({ ...draft, files: draft.files.filter((_, j) => j !== i) })
                  }
                />
              ))}
            </TileRow>
          </div>
        )}
        {draft.pastes.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {draft.pastes.map((paste, i) => (
              <PastedTextCard
                key={i}
                text={paste}
                onRemove={() =>
                  change({
                    ...draft,
                    pastes: draft.pastes.filter((_, j) => j !== i),
                  })
                }
              />
            ))}
          </div>
        )}
        <RichMarkdownEditor
          value={draft.text}
          tags={draftTags}
          parts={draftParts}
          onChange={(text, next, nextParts) => change({ ...draft, text }, next, nextParts)}
          onKeyDown={(e, view) => {
            // The composer's send key sends; plain Enter in a list or code edits the text.
            const command = e.ctrlKey || e.metaKey;
            const sends =
              readDevicePrefs().sendKey === "mod-enter"
                ? command
                : !command && !enterIsEditing(view.state);
            if (e.key === "Enter" && !e.shiftKey && !e.altKey && sends) {
              onSubmit();
              return true;
            }
            if (e.key === "Escape") {
              onCancel();
              return true;
            }
            return false;
          }}
          autoFocus
          className={cn(
            TEXTAREA_SURFACE_CLASS,
            "block max-h-[120px] min-h-[40px] overflow-y-auto rounded-md focus:border-ring focus:ring-[3px] focus:ring-ring/50",
          )}
        />
        <div className="flex justify-end gap-1.5">
          <button type="button" onClick={onCancel} className={USER_BUBBLE_EDIT_CANCEL_CLASS}>
            {msg("shared.agent.cancel")}
          </button>
          <button
            type="button"
            onClick={onSubmit}
            disabled={!value.trim() || disabled}
            className={USER_BUBBLE_EDIT_SEND_CLASS}
          >
            {msg("shared.agent.send")}
          </button>
        </div>
      </div>
    </div>
  );
}
