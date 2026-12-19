"use client";

import { Skeleton } from "@/shared/ui/skeleton";
import DOMPurify from "dompurify";
import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Check, Warning } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import type { AskAnswer, AskedQuestion, QuestionChoice } from "./types";
import { answerValues, arrowStep, moveStep, pickOption, unansweredCount } from "./types";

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
}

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
}: QuestionChoicesProps) {
  const buttonsRef = React.useRef<Array<HTMLButtonElement | null>>([]);
  const [focusedIndex, setFocusedIndex] = React.useState(0);
  const pressedLabels =
    selected === undefined ? null : new Set(Array.isArray(selected) ? selected : [selected]);

  // A fresh question resets the roving focus to its first option. Callers
  // rebuild the options array on every render, so the labels key the reset.
  const optionsKey = options.map((o) => o.label).join("\u0000");
  React.useEffect(() => {
    setFocusedIndex(0);
    buttonsRef.current = buttonsRef.current.slice(0, options.length);
  }, [optionsKey, options.length]);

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
              aria-pressed={pressedLabels ? pressed : undefined}
              onClick={() => onSelect(option.label, index)}
              className={cn(
                "group flex w-full items-start gap-2.5 rounded-lg border px-3 py-2.5 text-start",
                // The press shows at pointer-down, before the click lands.
                "transition-[color,background-color,border-color,scale] duration-100 ease-out motion-reduce:transition-none",
                "active:scale-[0.98] motion-reduce:active:scale-100",
                pressed ? "on-primary" : "border-border bg-background",
                "cursor-pointer hover:border-primary-fill/50 hover:bg-primary-fill/5",
                "focus-visible:border-primary-fill/60 focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40",
                "disabled:pointer-events-none disabled:opacity-50",
              )}
            >
              <span
                aria-hidden
                className={cn(
                  "mt-px flex size-5 shrink-0 items-center justify-center rounded-md text-[11px] font-medium tabular-nums",
                  pressed
                    ? "border on-primary"
                    : "border border-border/70 bg-muted text-muted-foreground",
                  "transition-colors duration-100 motion-reduce:transition-none",
                  "group-hover:border-primary-fill/40 group-hover:bg-primary-fill/10 group-hover:text-primary",
                )}
              >
                {index + 1}
              </span>
              <span className="flex min-w-0 flex-col gap-0.5">
                <span
                  className="self-start text-sm font-medium leading-snug text-foreground"
                  style={option.hue && !pressed ? { color: option.hue } : undefined}
                  dir="auto"
                >
                  {option.label}
                </span>
                {option.description && (
                  <span
                    className="self-start text-xs leading-snug text-muted-foreground"
                    dir="auto"
                  >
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
  "transition-[color,background-color,border-color,scale] duration-100 ease-out motion-reduce:transition-none",
  "active:scale-[0.98] motion-reduce:active:scale-100",
  "cursor-pointer hover:border-primary-fill/50 hover:bg-primary-fill/5",
  "focus-visible:border-primary-fill/60 focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40",
);
/** The number badge at a card's start. */
const BADGE = cn(
  "mt-px flex size-5 shrink-0 items-center justify-center rounded-md text-[11px] font-medium tabular-nums",
  "transition-colors duration-100 motion-reduce:transition-none",
);
const BADGE_IDLE = "border border-border/70 bg-muted text-muted-foreground";

// A preview shows static formatted text only: no tag or attribute that loads
// a file, runs code, styles the page, links away or takes focus.
const PREVIEW_TAGS = [
  "p",
  "br",
  "hr",
  "div",
  "span",
  "b",
  "strong",
  "i",
  "em",
  "u",
  "s",
  "del",
  "ins",
  "mark",
  "small",
  "sub",
  "sup",
  "code",
  "pre",
  "kbd",
  "samp",
  "blockquote",
  "ul",
  "ol",
  "li",
  "dl",
  "dt",
  "dd",
  "h1",
  "h2",
  "h3",
  "h4",
  "h5",
  "h6",
  "table",
  "caption",
  "thead",
  "tbody",
  "tfoot",
  "tr",
  "th",
  "td",
];
const PREVIEW_ATTRS = ["colspan", "rowspan", "dir"];

/** Clean an option preview for the panel: static formatting only. */
function sanitizePreview(html: string): string {
  if (!DOMPurify.isSupported) return "";
  return DOMPurify.sanitize(html, {
    ALLOWED_TAGS: PREVIEW_TAGS,
    ALLOWED_ATTR: PREVIEW_ATTRS,
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false,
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
  /** Muted line under a lone single-select question. */
  hint?: string;
  className?: string;
}

/**
 * The `ask_user` picker, as Claude Code's AskUserQuestion: each question's
 * options in `QuestionChoices`'s cards. The composer is the free-text path,
 * so the picker has no "Other" row (Gilad, 2026-12-17).
 * Several questions get a tab bar of their headers and a review step; a pick
 * on a single-select question records it and moves on. One single-select
 * question sends at the first pick, as `QuestionChoices` does.
 *
 * Keys, as in Claude Code: Up and Down move through the options and Next; Tab and Shift+Tab, or Left and Right, move between questions;
 * a digit picks; Escape declines.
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
  const tabsRef = React.useRef<HTMLDivElement>(null);
  const [step, setStep] = React.useState(0);
  /** The row that holds the roving tab stop: an option, then Next. */
  const [active, setActive] = React.useState(0);
  const [focusedOption, setFocusedOption] = React.useState<number | null>(null);
  const [hoveredOption, setHoveredOption] = React.useState<number | null>(null);
  /** Move focus to the new step only when the user moved there from inside the picker. */
  const focusStep = React.useRef(false);
  const several = questions.length > 1;
  const reviewing = several && step === questions.length;
  const question = reviewing ? undefined : questions[step];
  const answer = answers[step] ?? { picks: [], other: "" };

  React.useEffect(() => {
    if (!focusStep.current) return;
    focusStep.current = false;
    // The picker is in view here, so "nearest" only scrolls the tab row.
    tabsRef.current?.children[step]?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
    rootRef.current?.querySelector<HTMLElement>("[data-step-start]")?.focus();
  }, [step]);

  const goTo = (next: number) => {
    focusStep.current = true;
    setActive(0);
    setFocusedOption(null);
    setHoveredOption(null);
    setStep(next);
  };
  const withAnswer = (next: AskAnswer) => answers.map((a, i) => (i === step ? next : a));
  /** Multi-select Next: on to the next step, or send a lone question. */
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

  const rows = () =>
    Array.from(
      rootRef.current?.querySelectorAll<HTMLElement>("[data-ask-option]:not(:disabled)") ?? [],
    );
  const moveRow = (from: HTMLElement, delta: number) => {
    const els = rows();
    const at = els.indexOf(from);
    els[(at + delta + els.length) % els.length]?.focus();
  };
  /** Props that put a row in the roving tab order. */
  const rowProps = (index: number) => ({
    "data-ask-option": "",
    "data-step-start": index === 0 ? "" : undefined,
    tabIndex: index === active ? 0 : -1,
  });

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
    if (several && event.key === "Tab") {
      // Tab moves between questions, as in Claude Code; Up and Down reach
      // Next. Shift+Tab from the review goes back to the last
      // question, and Tab there reaches Cancel, then leaves the picker.
      let next = step;
      if (target.closest("[data-ask-rows]"))
        next = moveStep(step, event.shiftKey ? -1 : 1, questions.length);
      else if (target.closest("[data-ask-review]") && event.shiftKey) next = questions.length - 1;
      if (next !== step) {
        event.preventDefault();
        goTo(next);
      }
      return;
    }
    if (!question || !target.closest("[data-ask-rows]")) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      moveRow(target, event.key === "ArrowDown" ? 1 : -1);
    } else if (!typing && /^[1-9]$/.test(event.key)) {
      const index = Number(event.key) - 1;
      const choice = question.options[index];
      if (choice) {
        event.preventDefault();
        pick(choice.label);
      }
    }
  };

  // Hover shows its option's preview over the focused one until the pointer leaves.
  const previewOption = hoveredOption ?? focusedOption;
  const preview =
    question && previewOption !== null ? question.options[previewOption]?.preview : undefined;
  const previewId = `${id}-preview`;
  const panelId = `${id}-panel`;
  const questionId = `${id}-question`;
  const warningId = `${id}-unanswered`;
  const unanswered = unansweredCount(questions, answers);
  const nextIndex = question?.options.length ?? 0;
  const hintText = question?.multiSelect
    ? msg("agent.choices.hint_multi")
    : several
      ? undefined
      : hint;

  /** A row's badge: a number for single-select, a checkbox for multi-select. */
  const badge = (number: number, checked: boolean) =>
    question?.multiSelect ? (
      <span
        aria-hidden
        className={cn(BADGE, checked ? "border on-primary" : "border border-border bg-background")}
      >
        {checked && <Check className="size-3" />}
      </span>
    ) : (
      <span
        aria-hidden
        className={cn(
          BADGE,
          checked ? "border on-primary" : BADGE_IDLE,
          "group-hover:border-primary-fill/40 group-hover:bg-primary-fill/10 group-hover:text-primary",
        )}
      >
        {number}
      </span>
    );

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
        <p dir="auto" className="px-0.5 text-xs font-medium text-muted-foreground wrap-anywhere">
          {title}
        </p>
      )}
      {several && (
        <div
          ref={tabsRef}
          role="tablist"
          aria-label={msg("agent.choices.steps")}
          className="flex gap-1 overflow-x-auto pb-0.5 [scrollbar-width:thin]"
        >
          {[...questions.map((q) => q.header || q.question), msg("agent.choices.submit")].map(
            (label, index) => {
              const current = index === step;
              const done =
                index < questions.length &&
                answerValues(questions[index]!, answers[index]).length > 0;
              return (
                <button
                  key={index}
                  type="button"
                  role="tab"
                  id={`${id}-tab-${index}`}
                  aria-selected={current}
                  aria-controls={panelId}
                  tabIndex={current ? 0 : -1}
                  title={label}
                  onClick={() => goTo(index)}
                  className={cn(
                    "flex max-w-40 shrink-0 items-center gap-1 rounded-md px-2 py-0.5 text-xs font-medium",
                    "transition-colors duration-100 motion-reduce:transition-none",
                    "focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40",
                    current ? "border on-primary" : cn(BADGE_IDLE, "hover:border-primary-fill/40"),
                  )}
                >
                  {done && <Check aria-hidden className="size-3 shrink-0" />}
                  <span dir="auto" className="min-w-0 truncate">
                    {label}
                  </span>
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
            <p
              id={questionId}
              dir="auto"
              className="px-0.5 text-sm leading-snug text-foreground wrap-anywhere"
            >
              {question.question}
            </p>
            <div data-ask-rows className="flex flex-col gap-1.5">
              <div
                role="group"
                aria-labelledby={questionId}
                className="grid grid-cols-1 gap-1.5 @md:grid-cols-2"
              >
                {question.options.map((option, index) => {
                  const checked = answer.picks.includes(option.label);
                  return (
                    <button
                      key={`${step}-${index}-${option.label}`}
                      type="button"
                      {...rowProps(index)}
                      {...(question.multiSelect
                        ? { role: "checkbox", "aria-checked": checked }
                        : { "aria-pressed": checked })}
                      aria-describedby={preview && previewOption === index ? previewId : undefined}
                      onFocus={() => {
                        setActive(index);
                        setFocusedOption(index);
                      }}
                      onPointerEnter={() => setHoveredOption(index)}
                      onPointerLeave={() => setHoveredOption(null)}
                      onClick={() => pick(option.label)}
                      className={cn(CARD, checked ? "on-primary" : "border-border bg-background")}
                    >
                      {badge(index + 1, checked)}
                      <span className="flex min-w-0 flex-col gap-0.5 wrap-anywhere">
                        <span
                          className="self-start text-sm font-medium leading-snug text-foreground"
                          dir="auto"
                        >
                          {option.label}
                        </span>
                        {option.description && (
                          <span
                            className="self-start text-xs leading-snug text-muted-foreground"
                            dir="auto"
                          >
                            {option.description}
                          </span>
                        )}
                      </span>
                    </button>
                  );
                })}
              </div>
              {question.multiSelect && (
                <div className="flex justify-end">
                  <Button
                    size="sm"
                    {...rowProps(nextIndex)}
                    onFocus={() => {
                      setActive(nextIndex);
                      setFocusedOption(null);
                    }}
                    onClick={() => advance(answers)}
                    disabled={!several && unanswered > 0}
                  >
                    {step === questions.length - 1
                      ? msg("agent.choices.submit")
                      : msg("agent.choices.next")}
                  </Button>
                </div>
              )}
            </div>
            {preview && (
              <div
                id={previewId}
                role="region"
                aria-label={msg("agent.choices.preview")}
                dir="auto"
                className="max-h-60 overflow-auto rounded-lg border border-border/60 bg-muted/30 px-3 py-2.5 text-sm leading-snug text-foreground"
                // Sanitized above: static formatting only.
                dangerouslySetInnerHTML={{ __html: sanitizePreview(preview) }}
              />
            )}
            {hintText && (
              <p className="px-0.5 pt-0.5 text-xs text-muted-foreground/70">{hintText}</p>
            )}
          </>
        ) : (
          <div data-ask-review className="flex flex-col gap-1.5">
            <p className="px-0.5 text-sm font-medium text-foreground">
              {msg("agent.choices.review")}
            </p>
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
            <p
              id={warningId}
              role="status"
              className="flex items-center gap-1.5 px-0.5 text-xs text-muted-foreground empty:hidden"
            >
              {unanswered > 0 && (
                <>
                  <Warning aria-hidden className="size-3.5 shrink-0" />
                  {msg("agent.choices.unanswered")}
                </>
              )}
            </p>
            {/* Submit comes first in the tab order, as Claude Code focuses it; row-reverse keeps Cancel before it on screen. */}
            <div className="flex flex-row-reverse justify-start gap-1.5">
              <Button
                size="sm"
                data-step-start
                aria-describedby={unanswered > 0 ? warningId : undefined}
                onClick={() => onSubmit(answers)}
              >
                {msg("agent.choices.submit_answers")}
              </Button>
              <Button size="sm" variant="ghost" onClick={onDecline}>
                {msg("agent.choices.cancel")}
              </Button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
