"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { wslImageOf } from "@/shared/lib/wsl-image-paste";
import { DraftAttachments } from "@/shared/ui/agent/file-tiles";
import { TileRow } from "@/shared/ui/agent/media-attachments";
import { MultiSelectHint } from "@/shared/ui/agent/question-choices";
import { answerValues } from "@/shared/ui/agent/types";
import { ArrowSquareOut, CaretDown, Check, Plus } from "@/shared/ui/icons";
import { Kbd } from "@/shared/ui/kbd";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import type { AskAnswer } from "@/shared/ui/agent/types";

import type { InputFiles } from "../hooks/use-input-files";
import type { UserInputRequestPayload } from "../lib/types";
import { advanceInput, atPickLimit, inputAction, inputAnswered, pickInputOption } from "../lib/user-input";
import { UploadProgress } from "./UploadProgress";

/** A single-select pick shows its mark this long before the card moves on, as in T3 Code. */
const AUTO_ADVANCE_MS = 200;

const LAYERS = '[role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"]';

/** Focus is in a text field, where a bare digit types. */
function isEditable(target: EventTarget | null): boolean {
  return (
    target instanceof HTMLElement &&
    (target.isContentEditable || target.closest("input, textarea, [contenteditable=true]") !== null)
  );
}

/**
 * A local CLI's questions, as T3 Code's pending user-input panel: one question
 * at a time under its header and an "n/total" count, radio or checkbox rows
 * with digit keys, and Previous and Next. A pick on the last question, or Enter
 * on a multi-select one, sends every answer; only a touch device, which has no
 * Enter key, shows a submit button. The composer is the custom answer of the
 * question on screen, sent with Enter. An MCP server's form also has a Skip
 * button, and one that only wants consent has Accept or Done, and Decline.
 * A question with files waits for the user to send it, as T3 Code's does for its uploads.
 */
export function UserInputCard({
  request,
  late = false,
  answers,
  step,
  files,
  onChange,
  onSubmit,
}: {
  request: UserInputRequestPayload;
  /** The CLI no longer waits, so the answer goes as the next message. */
  late?: boolean;
  answers: AskAnswer[];
  /** The question on screen. */
  step: number;
  /** The files on the answers. */
  files?: InputFiles;
  onChange: (answers: AskAnswer[], step: number) => void;
  onSubmit: (answers: AskAnswer[]) => void;
}) {
  const { questions } = request;
  const index = Math.min(Math.max(step, 0), questions.length - 1);
  const question = questions[index]!;
  const answer = answers[index];
  const several = questions.length > 1;
  const isLast = index === questions.length - 1;
  const hasFiles = files?.attached.has(question.id) ?? false;
  const attach = files?.attach;
  const fileInput = React.useRef<HTMLInputElement>(null);
  // The pictures that the app still reads from the clipboard of Windows. The answer waits for them.
  const [reading, setReading] = React.useState(0);
  const withFiles = hasFiles || reading > 0;
  const cannotGo = !inputAnswered(question, answer, files?.attached) || Boolean(files?.blocked) || reading > 0;
  const [collapsed, setCollapsed] = React.useState(false);
  const timer = React.useRef<ReturnType<typeof setTimeout> | null>(null);
  /** The answers the pending auto-advance picked; any other change cancels it. */
  const picked = React.useRef<AskAnswer[] | null>(null);
  const card = React.useRef<HTMLElement>(null);
  const questionId = React.useId();

  const cancelAdvance = () => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    picked.current = null;
  };

  // A composer answer or a step change from outside replaces the pick the timer waits on.
  React.useEffect(() => {
    if (timer.current && answers !== picked.current) cancelAdvance();
  }, [answers, index]);

  /** Set when focus was in the card as the step changed; the next question's options replace the focused one. */
  const refocus = React.useRef(false);
  const moveTo = (all: AskAnswer[], next: number) => {
    refocus.current = card.current?.contains(document.activeElement) ?? false;
    onChange(all, next);
  };
  // As T3 Code, focus goes to the new question's picked option, else its first option, not to the page.
  React.useEffect(() => {
    if (!refocus.current) return;
    refocus.current = false;
    const options = card.current?.querySelector('[role="group"]');
    (options?.querySelector<HTMLElement>('[aria-pressed="true"]') ?? options?.querySelector<HTMLElement>("button"))?.focus();
  }, [index]);

  const go = (all: AskAnswer[]) => {
    cancelAdvance();
    if (files?.blocked || reading > 0) return;
    const next = advanceInput(questions, all, index, files?.attached);
    if (next === "submit") onSubmit(all);
    else moveTo(all, next);
  };
  // The timer fires after a render; it reads the answers and step of that render.
  const advance = React.useEffectEvent(() => go(answers));

  // The screen shows a pick as chosen at once, so a chat change, an edit or a closed tab must not drop it.
  const flush = React.useEffectEvent(() => {
    if (timer.current && picked.current) go(picked.current);
  });
  React.useEffect(() => {
    const onHide = () => flush();
    window.addEventListener("pagehide", onHide);
    return () => {
      window.removeEventListener("pagehide", onHide);
      flush();
    };
  }, []);

  const pick = (label: string) => {
    const all = questions.map((_, i) =>
      i === index ? pickInputOption(question, answer, label) : (answers[i] ?? { picks: [], other: "" }),
    );
    cancelAdvance();
    onChange(all, index);
    if (question.multiSelect || withFiles) return;
    picked.current = all;
    timer.current = setTimeout(advance, AUTO_ADVANCE_MS);
  };
  const act = (action: "accept" | "decline") => {
    cancelAdvance();
    onSubmit(inputAction(questions, action));
  };
  const pickFromKey = React.useEffectEvent(pick);
  // Enter must not answer "none of these" by accident, so it needs a pick first. Next and the touch button can.
  const enterSends = hasFiles || (question.multiSelect && answerValues(question, answer).length > 0);

  // Digits pick an option from anywhere in the chat; in the composer, Alt or Option plus the digit
  // does (Control too, on a Mac), so a bare digit still types, as in T3 Code. Other text fields keep their keys.
  // Enter sends a multi-select question from the same places: digits, and a click in Safari, leave focus on the page.
  const shortcuts = collapsed ? 0 : Math.min(question.options.length, 9);
  React.useEffect(() => {
    if (!shortcuts) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.metaKey || event.shiftKey) return;
      // A hidden card (a minimized chat), a key typed elsewhere on the page, and a dialog or menu
      // open over the chat keep their keys.
      const node = card.current;
      if (!node || node.checkVisibility?.({ visibilityProperty: true }) === false) return;
      const target = event.target instanceof Element ? event.target : null;
      const chat = node.closest("[data-agent-chat]");
      if (chat && target && target !== document.body && !chat.contains(target)) return;
      // A key typed in an approval card belongs to that card, wherever its focus is.
      if (target?.closest("[data-approval-card]")) return;
      const layer = target?.closest(LAYERS);
      if (layer && !layer.contains(node)) return;
      let digit: number;
      if (isEditable(event.target)) {
        if (!target?.closest("[data-agent-composer]")) return;
        const mac = /Mac/.test(navigator.platform);
        const optionDigit = event.altKey && !event.ctrlKey;
        if (!optionDigit && !(mac && event.ctrlKey && !event.altKey)) return;
        // As T3 Code: on a Mac, an Option+digit that types a character (UK "#", German "[") keeps typing.
        if (optionDigit && mac && /^[!-/:-~]$/.test(event.key)) return;
        const match = /^Digit([1-9])$/.exec(event.code);
        digit = match ? Number(match[1]) : Number.NaN;
      } else {
        if (event.altKey || event.ctrlKey) return;
        if (event.key === "Enter") {
          // Enter on a button or link presses it; the option group handles its own.
          if (!enterSends || event.repeat || target?.closest('button, a, summary, [role="button"]')) return;
          event.preventDefault();
          advance();
          return;
        }
        digit = Number.parseInt(event.key, 10);
      }
      if (!(digit >= 1 && digit <= shortcuts)) return;
      event.preventDefault();
      if (!event.repeat) pickFromKey(question.options[digit - 1]!.label);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [shortcuts, question, enterSends]);

  return (
    <section
      ref={card}
      aria-label={msg("agent.input.title")}
      onPaste={(event) => {
        // Pasted text belongs to the composer.
        const image = attach && wslImageOf(event.clipboardData);
        if (image) {
          event.preventDefault();
          cancelAdvance();
          setReading((count) => count + 1);
          void image.then((file) => {
            if (file) attach([file]);
            setReading((count) => count - 1);
          });
          return;
        }
        const pasted = [...event.clipboardData.files];
        if (!attach || !pasted.length || event.clipboardData.getData("text/plain")) return;
        event.preventDefault();
        cancelAdvance();
        attach(pasted);
      }}
      data-testid="user-input-card"
      className="app-own-colors flex flex-col border-t border-border/40 motion-safe:animate-in motion-safe:fade-in-0"
    >
      <div className="flex min-w-0 items-center">
        <button
          type="button"
          aria-expanded={!collapsed}
          title={collapsed ? msg("agent.input.show") : msg("agent.input.hide")}
          onClick={() => setCollapsed((c) => !c)}
          className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 px-4 py-1.5 text-start text-xs"
        >
          <span
            dir="auto"
            className={cn("min-w-0 text-muted-foreground", collapsed ? "max-w-1/2 truncate" : "wrap-anywhere")}
          >
            {question.header || msg("agent.input.title")}
          </span>
          {collapsed && (
            <>
              <span aria-hidden className="text-muted-foreground/50">
                ·
              </span>
              <span dir="auto" className="min-w-0 flex-1 truncate text-muted-foreground/80">
                {question.question || msg("agent.input.choose")}
              </span>
            </>
          )}
          <span className="ms-auto flex shrink-0 items-center gap-1.5 text-muted-foreground">
            {several && (
              <span className="tabular-nums" data-testid="user-input-count">
                {index + 1}/{questions.length}
              </span>
            )}
            <CaretDown
              aria-hidden
              className={cn("size-3 transition-transform", collapsed && "-rotate-90 rtl:rotate-90")}
            />
          </span>
        </button>
      </div>
      {!collapsed && (
        <div key={index} className="flex flex-col gap-1.5 ps-5.5 pe-4 pb-2 wrap-anywhere">
          <p id={questionId} dir="auto" className="whitespace-pre-wrap pt-0.5 text-sm text-foreground/85">
            {question.question || msg("agent.input.choose")}
          </p>
          {question.link && (
            <code dir="ltr" className="self-start rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-foreground">
              {question.link}
            </code>
          )}
          <div
            role="group"
            aria-labelledby={questionId}
            className="-ms-1.5"
            // Enter sends a multi-select question's checks instead of toggling the focused one.
            onKeyDown={(event) => {
              if (event.key !== "Enter" || !question.multiSelect) return;
              event.preventDefault();
              if (enterSends && !event.repeat) go(answers);
            }}
          >
            {question.options.map((option, i) => {
              const selected = !answer?.other.trim() && (answer?.picks.includes(option.label) ?? false);
              const full = !selected && atPickLimit(question, answer);
              return (
                <button
                  key={`${index}:${option.label}`}
                  type="button"
                  aria-pressed={selected}
                  // Not `disabled`, which would drop the focus of a keyboard user.
                  aria-disabled={full || undefined}
                  onClick={() => pick(option.label)}
                  className={cn(
                    "group flex w-full cursor-pointer items-start gap-2.5 rounded-md py-1.5 ps-1.5 text-start outline-none transition-colors duration-150",
                    "focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-primary/25",
                    selected ? "text-foreground" : full ? "cursor-default opacity-50" : "text-foreground/70 hover:bg-muted/30",
                  )}
                >
                  <span className="pointer-events-none flex h-5 shrink-0 items-center">
                    {question.multiSelect ? (
                      <span
                        aria-hidden
                        className={cn(
                          "flex size-4 items-center justify-center border",
                          selected ? "border-primary bg-primary text-primary-foreground" : "border-foreground/55 bg-background",
                        )}
                      >
                        {selected && <Check className="size-3" />}
                      </span>
                    ) : (
                      <span
                        aria-hidden
                        className="relative inline-flex size-4 items-center justify-center rounded-full border border-foreground/55 bg-background"
                      >
                        {selected && (
                          <span className="absolute -inset-px flex items-center justify-center rounded-full bg-primary before:size-1.5 before:rounded-full before:bg-primary-foreground" />
                        )}
                      </span>
                    )}
                  </span>
                  <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                    <span dir="auto" className="text-sm font-medium">
                      {option.label}
                    </span>
                    {option.description && option.description !== option.label && (
                      <span dir="auto" className="text-xs text-muted-foreground">
                        {option.description}
                      </span>
                    )}
                  </span>
                  {i < 9 && (
                    <span className="flex h-5 min-w-6 shrink-0 items-center justify-end">
                      <Kbd>{i + 1}</Kbd>
                    </span>
                  )}
                </button>
              );
            })}
          </div>
          {answer?.other.trim() && (
            <p dir="auto" className="text-xs text-muted-foreground" data-testid="user-input-custom">
              {answer.other}
            </p>
          )}
          {files && hasFiles && (
            <div className="flex flex-col gap-1.5" data-testid="user-input-files">
              <UploadProgress uploads={files.uploads} />
              <TileRow>
                <DraftAttachments
                  media={files.media}
                  onRemoveMedia={files.removeMedia}
                  files={files.cards}
                  originals={files.originals}
                  onRemove={files.removeCard}
                />
              </TileRow>
              {files.failed.map((name, i) => (
                <p key={`${i}:${name}`} dir="auto" className="text-xs text-destructive">
                  {msg("agent.media.upload_failed", { name })}
                </p>
              ))}
            </div>
          )}
          <div className={cn("flex items-center gap-2 pt-1", question.skippable && "flex-wrap justify-end")}>
            {attach && (
              <>
                <input
                  ref={fileInput}
                  type="file"
                  multiple
                  className="hidden"
                  onChange={(event) => {
                    const chosen = Array.from(event.target.files ?? []);
                    event.target.value = "";
                    cancelAdvance();
                    attach(chosen);
                  }}
                />
                <TooltipButton tooltip={msg("agent.input.attach")} side="top">
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-xs"
                    aria-label={msg("agent.input.attach")}
                    onClick={() => fileInput.current?.click()}
                  >
                    <Plus aria-hidden />
                  </Button>
                </TooltipButton>
              </>
            )}
            <p className={cn("min-w-0 flex-1 text-xs text-muted-foreground/70", question.skippable && "basis-40")}>
              {late && <span className="block">{msg("agent.input.late")}</span>}
              {late && hasFiles && <span className="block">{msg("agent.input.files_not_sent")}</span>}
              {files?.blocked && <span className="block">{files.blocked}</span>}
              {question.confirm ? (
                question.link && msg("agent.input.hint_link")
              ) : question.multiSelect ? (
                <>
                  {question.maxSelections !== undefined && (
                    <span className="block">
                      {formatMsg("agent.input.max_selections", { count: question.maxSelections })}
                    </span>
                  )}
                  <MultiSelectHint />
                </>
              ) : (
                !late &&
                msg(
                  question.options.length
                    ? "agent.input.hint"
                    : question.optional
                      ? "agent.input.hint_optional"
                      : "agent.input.hint_free",
                )
              )}
            </p>
            {question.link && (
              <Button size="sm" variant="outline" asChild>
                <a href={question.link} target="_blank" rel="noopener noreferrer">
                  <ArrowSquareOut aria-hidden className="size-3.5 rtl:-scale-x-100" />
                  {msg("agent.format.open_link")}
                </a>
              </Button>
            )}
            {question.skippable && (
              <Button size="sm" variant="outline" onClick={() => act("decline")}>
                {msg(question.confirm ? "agent.approval.decline" : "agent.secret_card.skip")}
              </Button>
            )}
            {question.confirm && (
              <Button size="sm" onClick={() => act("accept")}>
                {msg(question.link ? "agent.input.link_done" : "agent.input.accept")}
              </Button>
            )}
            {index > 0 && (
              <Button size="sm" variant="outline" onClick={() => {
                  cancelAdvance();
                  moveTo(answers, index - 1);
                }}>
                {msg("agent.input.previous")}
              </Button>
            )}
            {!isLast && (
              <Button size="sm" disabled={cannotGo} onClick={() => go(answers)}>
                {msg("agent.input.next")}
              </Button>
            )}
            {isLast && !question.confirm && (question.multiSelect || question.skippable || withFiles) && (
              <Button
                size="sm"
                disabled={cannotGo}
                // A form can go with empty fields, and a question with only files: no pick or typed text sends them.
                className={cn(!question.skippable && !withFiles && "hidden [@media(hover:none)_and_(pointer:coarse)]:inline-flex")}
                onClick={() => go(answers)}
              >
                {msg(several ? "agent.input.submit_all" : "agent.input.submit_one")}
              </Button>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
