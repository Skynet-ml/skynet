/** Answered ask_user questions: each question with its options, the picked ones marked. */

import type * as React from "react";

import { Check, PencilSimple } from "@/shared/ui/icons";
import { cn } from "@/shared/lib/utils";
import { msg } from "@/shared/lib/messages";
import { Button } from "@/shared/ui/primitives/button";
import { CopyButton } from "@/shared/ui/copy-button";
import { ForkButton } from "./fork-button";
import { MessageTime } from "./message-actions";
import { TaggedText } from "./model-tag-token";
import { shiftTags } from "./model-tags";
import type { AnsweredItem, ModelTag } from "./types";

/** A badge on a filled row: the row's own fill would hide a frame of the same color. */
export const BADGE_ON_FILL = "border border-primary-foreground/60 bg-primary-foreground/15";

/** One answer as a compact row. A picked row carries the picker's pressed look and a check. */
function AnswerRow({
  picked,
  hidden,
  badge,
  description,
  children,
}: {
  picked: boolean;
  /** Keep the row from screen readers. */
  hidden?: boolean;
  /** What stands before the text. */
  badge?: React.ReactNode;
  description?: string;
  children: string;
}) {
  return (
    <li
      aria-hidden={hidden || undefined}
      data-picked={picked ? "" : undefined}
      className={cn(
        "flex items-start gap-2 rounded-md border px-2.5 py-1.5",
        picked ? "on-primary on-ink-fill" : "border-border/50 text-muted-foreground",
      )}
    >
      {badge}
      <span className="flex min-w-0 flex-col wrap-anywhere">
        <span
          dir="auto"
          className={cn("text-sm leading-snug whitespace-pre-wrap", picked && "font-medium text-foreground")}
        >
          {children}
        </span>
        {description && (
          <span dir="auto" className="text-xs leading-snug text-muted-foreground">
            {description}
          </span>
        )}
      </span>
      {picked && <Check aria-hidden className="ms-auto mt-0.5 size-4 shrink-0 text-primary" />}
    </li>
  );
}

/**
 * One question's options, then the answer that is none of them. The rows that
 * are not picked are muted and hidden from screen readers, so those read only
 * the answer; with no answer they read them all.
 */
function AnswerRows({ item }: { item: AnsweredItem }) {
  const typed = item.options.length > 0 ? item.other : item.answer;
  if (!item.options.length && !typed) return null;
  return (
    <ul className="flex flex-col gap-1">
      {item.options.map((option, index) => {
        const picked = item.picks.includes(option.label);
        return (
          <AnswerRow
            key={option.label}
            picked={picked}
            hidden={!picked && Boolean(item.answer)}
            description={option.description}
            badge={
              <span
                aria-hidden
                className={cn(
                  "mt-px flex size-5 shrink-0 items-center justify-center rounded-md border text-[11px] font-medium tabular-nums",
                  picked ? BADGE_ON_FILL : "border-border/70 bg-muted",
                )}
              >
                {index + 1}
              </span>
            }
          >
            {option.label}
          </AnswerRow>
        );
      })}
      {typed && (
        // The empty badge puts the text in line with the options' text.
        <AnswerRow picked badge={item.options.length > 0 && <span aria-hidden className="size-5 shrink-0" />}>
          {typed}
        </AnswerRow>
      )}
    </ul>
  );
}

/**
 * Each question with its options and its answer.
 *
 * Args:
 *   answers: The questions; an empty answer reads as "No answer".
 *   pending: The questions still wait for the user, so a missing answer is not said.
 *   questionShown: The line above already shows the first question, so only screen readers get it here.
 */
export function AnsweredList({
  answers,
  pending = false,
  questionShown = false,
}: {
  answers: AnsweredItem[];
  pending?: boolean;
  questionShown?: boolean;
}) {
  return (
    <dl className="flex flex-col gap-3">
      {answers.map((item, index) => (
        <div key={index}>
          <dt
            dir="auto"
            className={questionShown && index === 0 ? "sr-only" : "text-xs leading-snug text-balance text-muted-foreground"}
          >
            {item.question}
          </dt>
          <dd className={cn("flex flex-col gap-1.5", !(questionShown && index === 0) && "mt-2")}>
            <AnswerRows item={item} />
            {!item.answer && !pending && (
              <p className="text-xs text-muted-foreground">{msg("agent.choices.no_answer")}</p>
            )}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/**
 * Show the confirmed answers in place of the user's bubble in the transcript.
 *
 * Args:
 *   answers: Each answered question with its options and picks; unanswered ones are left out.
 *   note: Text the user typed after the answers; may be empty.
 *   text: The message as sent, for the copy button.
 *   declined: The user declined the questions; the card says so in their language.
 *   onEdit: Edit and resend the answer, as on the user's bubble.
 *   editable: False while the agent streams.
 *   onFork: Start a new chat from before this answer; no button without it.
 *   createdAt: When the user sent the answer, shown on hover.
 */
export function AnsweredQuestion({
  answers,
  note,
  modelTags,
  text,
  declined = false,
  onEdit,
  editable = true,
  onFork,
  createdAt,
}: {
  answers: AnsweredItem[];
  note?: string;
  /** The models the message tags, with their places in `text`; the note is the end of it. */
  modelTags?: readonly ModelTag[];
  text: string;
  declined?: boolean;
  onEdit?: () => void;
  editable?: boolean;
  onFork?: () => void;
  createdAt?: number;
}) {
  return (
    <div className="flex flex-col items-end gap-1.5 group/user">
      {/* The rail's jump glow looks for this attribute. */}
      <div
        data-user-message-bubble
        className="flex w-full flex-col gap-3 rounded-lg border border-border bg-card px-3 py-2.5 text-start wrap-anywhere"
      >
        {declined && (
          <p dir="auto" className="text-sm leading-snug text-muted-foreground">
            {msg("agent.choices.declined")}
          </p>
        )}
        {answers.length > 0 && <AnsweredList answers={answers} />}
        {note && (
          <p dir="auto" className="whitespace-pre-wrap text-sm leading-snug text-foreground">
            {modelTags?.length ? (
              <TaggedText
                text={note}
                tags={shiftTags(modelTags, note.length - text.length, note.length)}
              />
            ) : (
              note
            )}
          </p>
        )}
      </div>
      <div
        className={cn(
          "flex items-center gap-0.5 -me-1",
          "opacity-0 group-hover/user:opacity-100 has-[:focus-visible]:opacity-100 transition-opacity",
          "any-pointer-coarse:opacity-100",
        )}
      >
        <CopyButton
          text={text}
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
        <MessageTime createdAt={createdAt} />
      </div>
    </div>
  );
}
