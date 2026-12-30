"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Warning } from "@/shared/ui/icons";

import type { ApprovalChoice } from "../lib/types";
import { BusyLabel } from "@/shared/ui/spinner";

/** The backend keeps at most this many characters of a note. */
export const DECLINE_NOTE_MAX_CHARS = 500;

interface ApprovalChoicesProps {
  /** The first answer: the tool's own confirm label, such as "Delete". */
  allowLabel: string;
  /** Show "Allow for this chat"; the backend says which tools it may cover. */
  chatRule: boolean;
  /** The chat-scope answer's label; a local CLI's approval reads "Always allow in this chat". */
  chatLabel?: string;
  /** A warning on the chat-scope answer only (T3 Code's option ``warning``). */
  chatWarning?: string;
  onResolve: (approved: boolean, choice?: ApprovalChoice) => void | Promise<void>;
  /** T3 Code's "Cancel turn": decline and stop the turn. The option shows only with it. */
  onCancel?: () => void | Promise<void>;
  /** False when the decline cannot carry a note: a local CLI's own approval takes only the decision. */
  declineNote?: boolean;
  /** True when a note with a yes reaches the agent; the backend says so for each request. */
  comment?: boolean;
  /** The rows the CLI offers; a row it did not offer would fail. Missing shows every row. */
  offered?: readonly Option[];
}

export type Option = "once" | "conversation" | "always" | "decline" | "cancel" | "comment";

/**
 * The numbered answers of an approval prompt (SKY-706), after Codex: allow
 * once, allow this tool for the rest of the chat, decline and tell the agent
 * what to do instead, cancel the turn, or allow once with a note. Number keys
 * pick the shown rows, the arrow keys move and Escape declines with no note.
 */
export function ApprovalChoices({
  allowLabel,
  chatRule,
  chatLabel,
  chatWarning,
  onResolve,
  onCancel,
  declineNote = true,
  comment = false,
  offered,
}: ApprovalChoicesProps) {
  const options = (
    [
      "once",
      ...(chatRule ? (["conversation"] as const) : []),
      // A permission that outlives the chat shows only when the CLI itself offers it.
      ...(offered?.includes("always") ? (["always"] as const) : []),
      "decline",
      ...(onCancel ? (["cancel"] as const) : []),
      ...(comment ? (["comment"] as const) : []),
    ] as Option[]
  ).filter((option) => !offered || offered.includes(option));
  const [focus, setFocus] = React.useState(0);
  const [note, setNote] = React.useState<string | null>(null);
  const [noteFor, setNoteFor] = React.useState<"decline" | "comment">("decline");
  const [busy, setBusy] = React.useState(false);
  const rows = React.useRef<Array<HTMLButtonElement | null>>([]);

  const resolve = async (approved: boolean, choice?: ApprovalChoice) => {
    if (busy) return;
    setBusy(true);
    try {
      await onResolve(approved, choice);
    } finally {
      setBusy(false);
    }
  };
  const pick = (option: Option) => {
    if (option === "cancel") {
      if (busy || !onCancel) return;
      setBusy(true);
      void Promise.resolve(onCancel()).finally(() => setBusy(false));
      return;
    }
    if (option === "decline" && !declineNote) {
      void resolve(false);
      return;
    }
    if (option === "decline" || option === "comment") {
      setNoteFor(option);
      setNote((n) => n ?? "");
      return;
    }
    void resolve(true, { scope: option });
  };
  const onKey = (e: React.KeyboardEvent) => {
    // T3: a held key answers one card only, never the next one that takes its place.
    if (e.repeat && !/^Arrow/.test(e.key)) {
      if (e.key === "Enter" || (e.target as HTMLElement).tagName !== "INPUT") e.preventDefault();
      return;
    }
    if (/^[0-9]$/.test(e.key) && !e.altKey && !e.metaKey && !e.ctrlKey) {
      // A digit typed in the note is text, not an answer.
      if ((e.target as HTMLElement).tagName === "INPUT") return;
      // A digit typed in the approval card is its own, so no question card below picks an answer with it.
      e.preventDefault();
      if (note !== null) return;
      const n = Number(e.key);
      if (!busy && n >= 1 && n <= options.length) pick(options[n - 1] as Option);
      return;
    }
    if (note !== null || busy) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const next = (focus + (e.key === "ArrowDown" ? 1 : options.length - 1)) % options.length;
      setFocus(next);
      rows.current[next]?.focus();
    } else if (e.key === "Escape" && options.includes("decline")) {
      e.preventDefault();
      void resolve(false);
    }
  };
  const label: Record<Option, string> = {
    once: allowLabel,
    conversation: chatLabel ?? msg("agent.approval.allow_chat"),
    always: msg("agent.approval.allow_always"),
    decline: declineNote ? msg("agent.approval.decline_with_note") : msg("agent.approval.decline"),
    cancel: msg("agent.approval.cancel_turn"),
    comment: msg("agent.approval.allow_with_note"),
  };

  return (
    <div role="group" aria-label={msg("agent.approval.choices")} onKeyDown={onKey} className="flex flex-col gap-0.5">
      {options.map((option, i) => {
        const warning = option === "conversation" ? chatWarning : undefined;
        return (
          <button
            key={option}
            ref={(el) => {
              rows.current[i] = el;
            }}
            type="button"
            data-option={option}
            title={warning}
            aria-description={warning}
            disabled={busy}
            onFocus={() => setFocus(i)}
            onClick={() => pick(option)}
            className={cn(
              "flex h-8 cursor-pointer items-center gap-2.5 rounded px-2 text-start text-[0.8125rem] outline-none transition-colors disabled:cursor-default disabled:opacity-60",
              focus === i ? "bg-accent text-foreground" : "text-foreground/85 hover:bg-accent/60",
            )}
          >
            <kbd className="flex size-5 shrink-0 items-center justify-center rounded border border-border font-sans text-[0.6875rem] tabular-nums text-muted-foreground">
              {i + 1}
            </kbd>
            <span className="min-w-0 truncate">{label[option]}</span>
            {warning && (
              <Warning
                aria-hidden
                data-testid="approval-option-warning"
                className="size-3 shrink-0 text-amber-600 dark:text-amber-400"
              />
            )}
          </button>
        );
      })}
      {note !== null && (
        <form
          className="flex items-center gap-1.5 pt-1.5 ps-9"
          onSubmit={(e) => {
            e.preventDefault();
            const text = note.trim();
            void resolve(noteFor === "comment", text ? { note: text } : undefined);
          }}
        >
          <Input
            autoFocus
            dir="auto"
            value={note}
            maxLength={DECLINE_NOTE_MAX_CHARS}
            onChange={(e) => setNote(e.target.value)}
            onKeyDown={(e) => {
              if (e.key !== "Escape") return;
              e.preventDefault();
              setNote(null);
              rows.current[options.indexOf(noteFor)]?.focus();
            }}
            placeholder={noteFor === "decline" ? msg("agent.approval.note_placeholder") : undefined}
            aria-label={msg(noteFor === "decline" ? "agent.approval.note_label" : "agent.approval.allow_note_label")}
            className="h-8 min-w-0 flex-1 rounded-md text-[0.8125rem]"
          />
          <Button type="submit" size="sm" disabled={busy}>
            <BusyLabel busy={busy} name="approval-note">{msg("agent.approval.send_note")}</BusyLabel>
          </Button>
        </form>
      )}
    </div>
  );
}
