"use client";

import { Skeleton } from "@/shared/ui/skeleton";
import DOMPurify from "dompurify";
import * as React from "react";
import { useReducedMotion } from "motion/react";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Check, Warning } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import type { AskAnswer, AskedQuestion, QuestionChoice } from "./types";
import { answerValues, arrowStep, moveStep, pickOption, typeOther, unansweredCount } from "./types";

interface QuestionChoicesProps {
  options: QuestionChoice[];
  /** Send the picked option's label as the user's answer. */
  onSelect: (label: string, index: number) => void;
  /**
   * Label(s) of the current answer, drawn pressed. For pickers that answer
   * in place (a revisited question, a multi-select confirmed elsewhere);
   * absent, the cards look and behave exactly as before.
   */
  selected?: string | string[];
  disabled?: boolean;
  /** Muted line pointing at the composer for a free-text answer. */
  hint?: string;
  /** Localized accessible name for the option group. */
  ariaLabel?: string;
  className?: string;
  /**
   * Press and hold a card to pick it and move on. A tap (or a short Enter or
   * Space) still only selects through `onSelect`. Absent, cards act on a tap.
   */
  onConfirm?: (label: string, index: number) => void;
}

/** How long a card must be held to confirm it. */
const HOLD_MS = 650;
/** The confirmed card shows its check this long before `onConfirm` moves on. */
const CONFIRM_SHOW_MS = 220;

/**
 * The Claude Code / Codex-style multiple-choice answer picker: 2-4 option
 * cards, each a short label plus a one-line description, selectable by click,
 * digit key, or arrow-then-Enter. Picking one sends its label as the answer;
 * the composer below is always the free-text ("something else") path, so this
 * never renders an explicit "other" card. Rendered in place of a plain quick-
 * reply row beneath an interviewer's question.
 */
export function QuestionChoices({
  options,
  onSelect,
  selected,
  disabled,
  hint,
  ariaLabel,
  className,
  onConfirm,
}: QuestionChoicesProps) {
  const buttonsRef = React.useRef<Array<HTMLButtonElement | null>>([]);
  const [focusedIndex, setFocusedIndex] = React.useState(0);
  const reduceMotion = useReducedMotion() ?? false;
  /** The card under a press that has not ended yet. */
  const [holding, setHolding] = React.useState<number | null>(null);
  const [confirmed, setConfirmed] = React.useState<number | null>(null);
  const holdTimer = React.useRef<ReturnType<typeof setTimeout> | null>(null);
  const confirmTimer = React.useRef<ReturnType<typeof setTimeout> | null>(null);
  /** A completed hold also ends in a click, which must not select again. */
  const swallowClick = React.useRef(false);

  React.useEffect(
    () => () => {
      if (holdTimer.current) clearTimeout(holdTimer.current);
      if (confirmTimer.current) clearTimeout(confirmTimer.current);
    },
    [],
  );

  const startHold = (index: number) => {
    if (!onConfirm || disabled || confirmed !== null || holdTimer.current) return;
    swallowClick.current = false;
    setHolding(index);
    holdTimer.current = setTimeout(() => {
      holdTimer.current = null;
      swallowClick.current = true;
      setHolding(null);
      setConfirmed(index);
      navigator.vibrate?.(12);
      const label = options[index]!.label;
      confirmTimer.current = setTimeout(() => onConfirm(label, index), CONFIRM_SHOW_MS);
    }, HOLD_MS);
  };

  /** End a press early; the fill drains back. */
  const cancelHold = () => {
    if (!holdTimer.current) return false;
    clearTimeout(holdTimer.current);
    holdTimer.current = null;
    setHolding(null);
    return true;
  };
  const pressedLabels =
    selected === undefined ? null : new Set(Array.isArray(selected) ? selected : [selected]);

  // A fresh question resets the roving focus to its first option.
  React.useEffect(() => {
    setFocusedIndex(0);
    buttonsRef.current = buttonsRef.current.slice(0, options.length);
  }, [options]);

  const moveFocus = (delta: number) => {
    setFocusedIndex((prev) => {
      const next = (prev + delta + options.length) % options.length;
      buttonsRef.current[next]?.focus();
      return next;
    });
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (disabled) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      moveFocus(1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      moveFocus(-1);
    } else if (/^[1-9]$/.test(event.key)) {
      const choice = options[Number(event.key) - 1];
      if (choice) {
        event.preventDefault();
        onSelect(choice.label, Number(event.key) - 1);
      }
    }
  };

  if (options.length === 0) return null;

  return (
    <div
      role="group"
      aria-label={ariaLabel}
      onKeyDown={handleKeyDown}
      className={cn(
        "@container flex flex-col gap-1.5 border-t border-border/40 px-4 pb-1 pt-3",
        "motion-safe:animate-in motion-safe:fade-in-0 motion-safe:slide-in-from-bottom-1",
        className,
      )}
    >
      {/* Two columns once the surface fits a label and its description side
          by side, so four options stop stacking into a column that pushes
          the question itself out of the thread above. */}
      <div className="grid grid-cols-1 gap-1.5 @md:grid-cols-2">
        {options.map((option, index) => {
          const pressed = pressedLabels?.has(option.label);
          const isHeld = holding === index;
          const done = confirmed === index;
          return (
            <button
              key={`${index}-${option.label}`}
              ref={(el) => {
                buttonsRef.current[index] = el;
              }}
              type="button"
              disabled={disabled}
              tabIndex={index === focusedIndex ? 0 : -1}
              onFocus={() => setFocusedIndex(index)}
              aria-pressed={pressedLabels ? pressed || done : undefined}
              onClick={() => {
                if (swallowClick.current) {
                  swallowClick.current = false;
                  return;
                }
                onSelect(option.label, index);
              }}
              {...(onConfirm && {
                onPointerDown: (event: React.PointerEvent) => {
                  if (event.button === 0) startHold(index);
                },
                onPointerUp: cancelHold,
                onPointerLeave: cancelHold,
                onPointerCancel: cancelHold,
                // A held finger would open the touch callout or the context menu.
                onContextMenu: (event: React.MouseEvent) => event.preventDefault(),
                onKeyDown: (event: React.KeyboardEvent) => {
                  if (event.key !== "Enter" && event.key !== " ") return;
                  // The key's own click would select at once; the release decides.
                  event.preventDefault();
                  if (!event.repeat) startHold(index);
                },
                onKeyUp: (event: React.KeyboardEvent) => {
                  if (event.key !== "Enter" && event.key !== " ") return;
                  event.preventDefault();
                  if (cancelHold()) onSelect(option.label, index);
                },
              })}
              style={
                onConfirm && !reduceMotion
                  ? {
                      transform: done ? undefined : isHeld ? "scale(0.985)" : undefined,
                      transition: `transform ${isHeld ? HOLD_MS : 160}ms cubic-bezier(0.16, 1, 0.3, 1), background-color 100ms, border-color 100ms`,
                    }
                  : undefined
              }
              className={cn(
                "group flex w-full items-start gap-2.5 rounded-lg border px-3 py-2.5 text-start",
                "transition-colors duration-100 motion-reduce:transition-none",
                onConfirm &&
                  "relative isolate overflow-hidden select-none [-webkit-touch-callout:none] [touch-action:manipulation]",
                done && !reduceMotion && "motion-safe:animate-[choice-confirm_220ms_cubic-bezier(0.16,1,0.3,1)]",
                pressed || done ? "on-primary" : "border-border bg-background",
                "cursor-pointer hover:border-primary-fill/50 hover:bg-primary-fill/5",
                "focus-visible:border-primary-fill/60 focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40",
                "disabled:pointer-events-none disabled:opacity-50",
              )}
            >
              {onConfirm && (
                // The hold fills the card from the side the text starts on, at a
                // steady pace so the user can read how long is left; a release
                // drains it fast. Reduced motion fades the fill in place instead.
                <span
                  aria-hidden
                  className={cn(
                    "pointer-events-none absolute inset-0 -z-10 origin-left rtl:origin-right",
                    pressed ? "bg-primary-foreground/20" : "bg-primary-fill/25",
                  )}
                  style={
                    reduceMotion
                      ? {
                          opacity: isHeld ? 1 : 0,
                          transition: `opacity ${isHeld ? HOLD_MS : 120}ms linear`,
                        }
                      : {
                          transform: `scaleX(${isHeld ? 1 : 0})`,
                          transition: isHeld
                            ? `transform ${HOLD_MS}ms linear`
                            : "transform 180ms cubic-bezier(0.16, 1, 0.3, 1)",
                        }
                  }
                />
              )}
              <span
                aria-hidden
                className={cn(
                  "mt-px flex size-5 shrink-0 items-center justify-center rounded-md text-[11px] font-medium tabular-nums",
                  pressed || done
                    ? "border on-primary"
                    : "border border-border/70 bg-muted text-muted-foreground",
                  "transition-colors duration-100 motion-reduce:transition-none",
                  "group-hover:border-primary-fill/40 group-hover:bg-primary-fill/10 group-hover:text-primary",
                )}
              >
                {done ? <Check className="size-3" /> : index + 1}
              </span>
              <span className="flex min-w-0 flex-col gap-0.5">
                <span className="text-sm font-medium leading-snug text-foreground" dir="auto">
                  {option.label}
                </span>
                {option.description && (
                  <span className="text-xs leading-snug text-muted-foreground" dir="auto">
                    {option.description}
                  </span>
                )}
              </span>
            </button>
          );
        })}
      </div>
      {hint && <p className="px-0.5 pt-0.5 text-xs text-muted-foreground/70">{hint}</p>}
    </div>
  );
}

/**
 * Placeholder rendered while the interviewer is still composing its answer
 * options: two pulsing option-card shapes in `QuestionChoices`'s exact
 * geometry, so the real choices land without a layout shift.
 */
export function QuestionChoicesSkeleton({ className }: { className?: string }) {
  return (
    <div
      aria-hidden
      className={cn(
        "@container flex flex-col gap-1.5 border-t border-border/40 px-4 pb-1 pt-3",
        "motion-safe:animate-in motion-safe:fade-in-0",
        className,
      )}
    >
      <div className="grid grid-cols-1 gap-1.5 @md:grid-cols-2">
        {[0, 1].map((index) => (
          <div
            key={index}
            className="flex w-full items-start gap-2.5 rounded-lg border border-border/60 bg-background px-3 py-2.5"
          >
            <Skeleton width={20} height={20} containerClassName="mt-px shrink-0 leading-none" />
            <span className="flex min-w-0 flex-1 flex-col gap-1.5 py-0.5">
              <Skeleton height={14} containerClassName="w-2/5 leading-none" />
              <Skeleton height={12} containerClassName="w-3/4 leading-none" />
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

/** An option card's resting look, the same as a `QuestionChoices` card. */
const CARD = cn(
  "group flex w-full items-start gap-2.5 rounded-lg border px-3 py-2.5 text-start",
  "transition-colors duration-100 motion-reduce:transition-none",
  "cursor-pointer hover:border-primary-fill/50 hover:bg-primary-fill/5",
  "focus-visible:border-primary-fill/60 focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40",
);
/** The number badge at a card's start. */
const BADGE = cn(
  "mt-px flex size-5 shrink-0 items-center justify-center rounded-md text-[11px] font-medium tabular-nums",
  "transition-colors duration-100 motion-reduce:transition-none",
);
const BADGE_IDLE = "border border-border/70 bg-muted text-muted-foreground";

// No tag or attribute that loads a file, runs code, styles the page or links
// away: a preview only shows the option, inside the chat's own layout.
const PREVIEW_FORBID_TAGS = [
  "style", "link", "meta", "base", "img", "picture", "source", "video", "audio", "track",
  "iframe", "object", "embed", "form", "input", "button", "textarea", "select",
];
const PREVIEW_FORBID_ATTR = [
  "style", "class", "id", "src", "srcset", "href", "action", "formaction", "poster", "background", "ping",
];

/**
 * Clean an option preview for the panel. DOMPurify already drops scripts and
 * event handlers; this also drops styles, remote resources and links.
 */
function sanitizePreview(html: string): string {
  if (!DOMPurify.isSupported) return "";
  return DOMPurify.sanitize(html, {
    USE_PROFILES: { html: true },
    FORBID_TAGS: PREVIEW_FORBID_TAGS,
    FORBID_ATTR: PREVIEW_FORBID_ATTR,
  });
}

interface AskQuestionsProps {
  /** Short title over the questions; may be empty. */
  title?: string;
  questions: AskedQuestion[];
  /** One answer per question, owned by the caller so a typed message can carry them. */
  answers: AskAnswer[];
  onAnswersChange: (answers: AskAnswer[]) => void;
  /** Send the answers; unanswered questions are empty. */
  onSubmit: (answers: AskAnswer[]) => void;
  /** Escape or Cancel: the user does not answer. */
  onDecline: () => void;
  /** Muted line under a single question. */
  hint?: string;
  className?: string;
}

/**
 * The `ask_user` picker, as Claude Code's AskUserQuestion: each question's
 * options in `QuestionChoices`'s cards, plus an "Other" row to type in.
 * Several questions get a tab bar of their headers and a review step; a pick
 * on a single-select question records it and moves on. One single-select
 * question sends at the first pick, as `QuestionChoices` does.
 */
export function AskQuestions({
  title,
  questions,
  answers,
  onAnswersChange,
  onSubmit,
  onDecline,
  hint,
  className,
}: AskQuestionsProps) {
  const id = React.useId();
  const rootRef = React.useRef<HTMLDivElement>(null);
  const [step, setStep] = React.useState(0);
  const [focusedOption, setFocusedOption] = React.useState<number | null>(null);
  /** Move focus to the new step only when the user moved there from inside the picker. */
  const focusStep = React.useRef(false);
  const several = questions.length > 1;
  const reviewing = several && step === questions.length;
  const question = reviewing ? undefined : questions[step];
  const answer = answers[step] ?? { picks: [], other: "" };

  React.useEffect(() => {
    if (!focusStep.current) return;
    focusStep.current = false;
    rootRef.current?.querySelector<HTMLElement>("[data-step-start]")?.focus();
  }, [step]);

  const goTo = (next: number) => {
    focusStep.current = true;
    setFocusedOption(null);
    setStep(next);
  };
  const withAnswer = (next: AskAnswer) => answers.map((a, i) => (i === step ? next : a));
  /** Multi-select Next, or Enter in the Other row: on to the next step, or send a lone question. */
  const advance = (all: AskAnswer[]) => {
    if (several) goTo(step + 1);
    else onSubmit(all);
  };
  const pick = (label: string) => {
    if (!question) return;
    const all = withAnswer(pickOption(question, answer, label));
    onAnswersChange(all);
    if (!question.multiSelect) advance(all);
  };

  const optionEls = () =>
    Array.from(rootRef.current?.querySelectorAll<HTMLElement>("[data-ask-option]") ?? []);
  const moveOption = (from: HTMLElement, delta: number) => {
    const els = optionEls();
    const at = els.indexOf(from);
    els[(at + delta + els.length) % els.length]?.focus();
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.preventDefault();
      onDecline();
      return;
    }
    const target = event.target as HTMLElement;
    const typing = target instanceof HTMLInputElement;
    if (several && !typing) {
      const rtl = getComputedStyle(event.currentTarget).direction === "rtl";
      const delta = arrowStep(event.key, rtl);
      if (delta) {
        event.preventDefault();
        goTo(moveStep(step, delta, questions.length));
        return;
      }
    }
    // Tab moves between questions from an option, as in Claude Code; at the
    // first or last step it leaves the picker as usual.
    if (several && event.key === "Tab" && target.closest("[data-ask-options]")) {
      const next = moveStep(step, event.shiftKey ? -1 : 1, questions.length);
      if (next !== step) {
        event.preventDefault();
        goTo(next);
      }
      return;
    }
    if (!question || !target.closest("[data-ask-options]")) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      moveOption(target, event.key === "ArrowDown" ? 1 : -1);
    } else if (!typing && /^[1-9]$/.test(event.key)) {
      const index = Number(event.key) - 1;
      const choice = question.options[index];
      if (choice) {
        event.preventDefault();
        pick(choice.label);
      } else if (index === question.options.length) {
        event.preventDefault();
        optionEls()[index]?.focus();
      }
    }
  };

  const preview = question && focusedOption !== null ? question.options[focusedOption]?.preview : undefined;
  const panelId = `${id}-panel`;
  const unanswered = unansweredCount(questions, answers);

  return (
    <div
      ref={rootRef}
      role="group"
      aria-label={title || msg("agent.choices.label")}
      onKeyDown={handleKeyDown}
      className={cn(
        "@container flex flex-col gap-1.5 border-t border-border/40 px-4 pb-1 pt-3",
        "motion-safe:animate-in motion-safe:fade-in-0 motion-safe:slide-in-from-bottom-1",
        className,
      )}
    >
      {title && (
        <p dir="auto" className="px-0.5 text-xs font-medium text-muted-foreground">
          {title}
        </p>
      )}
      {several && (
        <div role="tablist" aria-label={msg("agent.choices.steps")} className="flex flex-wrap gap-1">
          {[...questions.map((q) => q.header || q.question), msg("agent.choices.submit")].map(
            (label, index) => {
              const current = index === step;
              const done = index < questions.length && answerValues(questions[index]!, answers[index]).length > 0;
              return (
                <button
                  key={index}
                  type="button"
                  role="tab"
                  id={`${id}-tab-${index}`}
                  aria-selected={current}
                  aria-controls={panelId}
                  tabIndex={current ? 0 : -1}
                  onClick={() => goTo(index)}
                  className={cn(
                    "flex items-center gap-1 rounded-md px-2 py-0.5 text-xs font-medium",
                    "transition-colors duration-100 motion-reduce:transition-none",
                    "focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40",
                    current ? "border on-primary" : cn(BADGE_IDLE, "hover:border-primary-fill/40"),
                  )}
                >
                  {done && <Check aria-hidden className="size-3" />}
                  <span dir="auto">{label}</span>
                </button>
              );
            },
          )}
        </div>
      )}
      <div
        id={panelId}
        role={several ? "tabpanel" : undefined}
        aria-labelledby={several ? `${id}-tab-${step}` : undefined}
        className="flex flex-col gap-1.5"
      >
        {question ? (
          <>
            {several && (
              <p dir="auto" className="px-0.5 text-sm leading-snug text-foreground">
                {question.question}
              </p>
            )}
            <div
              data-ask-options
              role="group"
              aria-label={question.question || undefined}
              className="grid grid-cols-1 gap-1.5 @md:grid-cols-2"
            >
              {question.options.map((option, index) => {
                const checked = answer.picks.includes(option.label);
                return (
                  <button
                    key={`${step}-${index}-${option.label}`}
                    type="button"
                    data-ask-option
                    data-step-start={index === 0 ? "" : undefined}
                    {...(question.multiSelect
                      ? { role: "checkbox", "aria-checked": checked }
                      : { "aria-pressed": checked })}
                    onFocus={() => setFocusedOption(index)}
                    onPointerEnter={() => option.preview && setFocusedOption(index)}
                    onClick={() => pick(option.label)}
                    className={cn(CARD, checked ? "on-primary" : "border-border bg-background")}
                  >
                    <span
                      aria-hidden
                      className={cn(
                        BADGE,
                        checked ? "border on-primary" : BADGE_IDLE,
                        "group-hover:border-primary-fill/40 group-hover:bg-primary-fill/10 group-hover:text-primary",
                      )}
                    >
                      {question.multiSelect && checked ? <Check className="size-3" /> : index + 1}
                    </span>
                    <span className="flex min-w-0 flex-col gap-0.5">
                      <span className="text-sm font-medium leading-snug text-foreground" dir="auto">
                        {option.label}
                      </span>
                      {option.description && (
                        <span className="text-xs leading-snug text-muted-foreground" dir="auto">
                          {option.description}
                        </span>
                      )}
                    </span>
                  </button>
                );
              })}
              <label
                className={cn(
                  CARD,
                  "cursor-text border-border bg-background",
                  "focus-within:border-primary-fill/60 focus-within:ring-[3px] focus-within:ring-ring/40",
                )}
              >
                <span aria-hidden className={cn(BADGE, BADGE_IDLE)}>
                  {question.multiSelect && answer.other.trim() ? (
                    <Check className="size-3" />
                  ) : (
                    question.options.length + 1
                  )}
                </span>
                <input
                  data-ask-option
                  dir="auto"
                  value={answer.other}
                  aria-label={msg("agent.choices.other")}
                  placeholder={msg("agent.choices.other_placeholder")}
                  onFocus={() => setFocusedOption(null)}
                  onChange={(event) => onAnswersChange(withAnswer(typeOther(question, answer, event.target.value)))}
                  onKeyDown={(event) => {
                    if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
                    event.preventDefault();
                    if (answer.other.trim()) advance(answers);
                  }}
                  className="min-w-0 flex-1 bg-transparent text-sm font-medium leading-snug text-foreground outline-none placeholder:font-normal placeholder:text-muted-foreground"
                />
              </label>
            </div>
            {preview && (
              <div
                role="region"
                aria-label={msg("agent.choices.preview")}
                dir="auto"
                className="rounded-lg border border-border/60 bg-muted/30 px-3 py-2.5 text-sm leading-snug text-foreground wrap-anywhere"
                // Sanitized above: no scripts, handlers, styles or remote resources.
                dangerouslySetInnerHTML={{ __html: sanitizePreview(preview) }}
              />
            )}
            {question.multiSelect && (
              <div className="flex justify-end">
                <Button size="sm" onClick={() => advance(answers)} disabled={!several && unanswered > 0}>
                  {step === questions.length - 1 ? msg("agent.choices.submit") : msg("agent.choices.next")}
                </Button>
              </div>
            )}
            {!several && hint && <p className="px-0.5 pt-0.5 text-xs text-muted-foreground/70">{hint}</p>}
          </>
        ) : (
          <>
            <p className="px-0.5 text-sm font-medium text-foreground">{msg("agent.choices.review")}</p>
            <dl className="flex flex-col gap-1.5 rounded-lg border border-border bg-background px-3 py-2.5 wrap-anywhere">
              {questions.map((q, index) => {
                const values = answerValues(q, answers[index]);
                return (
                  <div key={index} className="flex flex-col gap-0.5">
                    <dt dir="auto" className="text-xs leading-snug text-muted-foreground">
                      {q.question}
                    </dt>
                    <dd
                      dir="auto"
                      className={cn(
                        "text-sm leading-snug",
                        values.length ? "font-medium text-foreground" : "text-muted-foreground/70",
                      )}
                    >
                      {values.length ? values.join(", ") : msg("agent.choices.not_answered")}
                    </dd>
                  </div>
                );
              })}
            </dl>
            {unanswered > 0 && (
              <p className="flex items-center gap-1.5 px-0.5 text-xs text-muted-foreground">
                <Warning aria-hidden className="size-3.5 shrink-0" />
                {msg("agent.choices.unanswered")}
              </p>
            )}
            <div className="flex justify-end gap-1.5">
              <Button size="sm" variant="ghost" onClick={onDecline}>
                {msg("agent.choices.cancel")}
              </Button>
              <Button size="sm" data-step-start onClick={() => onSubmit(answers)}>
                {msg("agent.choices.submit_answers")}
              </Button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
