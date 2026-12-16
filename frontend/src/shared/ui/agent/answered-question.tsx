/** Answered ask_user questions: each question, then its answer with a check. */

import { PencilSimple } from "@/shared/ui/icons";
import { cn } from "@/shared/lib/utils";
import { msg } from "@/shared/lib/messages";
import { Button } from "@/shared/ui/primitives/button";
import { CopyButton } from "@/shared/ui/copy-button";
import { ForkButton } from "./fork-button";
import { MessageTime } from "./message-actions";

/**
 * Show the confirmed answers in place of the user's bubble in the transcript.
 *
 * Args:
 *   answers: Each answered question with its answer; unanswered ones are left out.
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
  text,
  declined = false,
  onEdit,
  editable = true,
  onFork,
  createdAt,
}: {
  answers: Array<{ question: string; answer: string }>;
  note?: string;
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
        {answers.length > 0 && (
          <dl className="flex flex-col gap-3">
            {answers.map(({ question, answer }, index) => (
              <div key={index}>
                <dt dir="auto" className="text-xs leading-snug text-balance text-muted-foreground">
                  {question}
                </dt>
                <dd className="mt-2 flex items-start gap-2.5 text-sm font-medium leading-snug text-foreground">
                  {/* The Feather check, shared with the Mac app's startup timeline. */}
                  <svg
                    viewBox="0 0 24 24"
                    aria-hidden
                    className="size-5 shrink-0 fill-none stroke-current text-primary"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  >
                    <path
                      d="M3 11.4Q6.6 12.4 9.1 18.3C12.2 12.8 16.2 7.7 21 5.3"
                      strokeWidth={2.65}
                    />
                    <path d="M14.8 17.8Q17 14.1 20.4 12" strokeWidth={2} opacity={0.72} />
                  </svg>
                  <span dir="auto" className="min-w-0 text-pretty">
                    {answer}
                  </span>
                </dd>
              </div>
            ))}
          </dl>
        )}
        {note && (
          <p dir="auto" className="whitespace-pre-wrap text-sm leading-snug text-foreground">
            {note}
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
