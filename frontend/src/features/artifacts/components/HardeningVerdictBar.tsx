"use client";

import * as React from "react";

import { cn } from "@/shared/lib/utils";
import { Button } from "@/shared/ui/primitives/button";
import { Textarea } from "@/shared/ui/primitives/textarea";

const NOTE_MAX = 4000;

/** The verdict on one edge case: real problem, not a problem, or skip to the next. */
type VerdictProps = {
  mode: "verdict";
  labels: { bar: string; confirm: string; reject: string; skip: string };
  /** The user's current verdict on the shown edge case. */
  current: "confirmed" | "rejected" | null;
  onVerdict: (confirmed: boolean) => void;
  /** Absent when no edge case waits for a verdict, so there is nothing to skip to. */
  onSkip?: () => void;
};

/** The decision on the round's fix: approve, or reject with a note for the agent. */
type FixProps = {
  mode: "fix";
  labels: { bar: string; approve: string; reject: string; noteLabel: string; sendNote: string; cancel: string };
  /** A check fails or still runs, so approve stays off. */
  blocked: boolean;
  onDecide: (approve: boolean, note?: string) => void;
};

/**
 * The hardening decision bar (SKY-1056). Skynet draws it outside the edge
 * case's frame, because a verdict and a fix decision change the metric and
 * the generated page must not press them. It stays at the bottom of its
 * scroll area, so at phone width it stays at the bottom of the screen. It
 * uses only start and end sides, so it mirrors in RTL.
 *
 * Args:
 *   props: The mode, its translated labels, `busy` while a user action is out,
 *     and the mode's callbacks.
 */
export function HardeningVerdictBar(props: (VerdictProps | FixProps) & { busy: boolean; className?: string }) {
  const [noting, setNoting] = React.useState(false);
  const [note, setNote] = React.useState("");
  const noteId = React.useId();
  const { busy } = props;

  let body: React.ReactNode;
  if (props.mode === "verdict") {
    const { labels, current } = props;
    body = (
      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="sm"
          variant={current === "confirmed" ? "default" : "outline"}
          aria-pressed={current === "confirmed"}
          disabled={busy}
          onClick={() => props.onVerdict(true)}
        >
          {labels.confirm}
        </Button>
        <Button
          size="sm"
          variant={current === "rejected" ? "secondary" : "outline"}
          aria-pressed={current === "rejected"}
          disabled={busy}
          onClick={() => props.onVerdict(false)}
        >
          {labels.reject}
        </Button>
        {props.onSkip && (
          <Button size="sm" variant="ghost" className="ms-auto" disabled={busy} onClick={props.onSkip}>
            {labels.skip}
          </Button>
        )}
      </div>
    );
  } else if (noting) {
    const { labels } = props;
    body = (
      <div className="space-y-2">
        <label htmlFor={noteId} className="text-sm font-medium">
          {labels.noteLabel}
        </label>
        <Textarea
          id={noteId}
          autoFocus
          rows={3}
          maxLength={NOTE_MAX}
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
        <div className="flex flex-wrap gap-2">
          <Button size="sm" disabled={busy || !note.trim()} onClick={() => props.onDecide(false, note.trim())}>
            {labels.sendNote}
          </Button>
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => setNoting(false)}>
            {labels.cancel}
          </Button>
        </div>
      </div>
    );
  } else {
    const { labels, blocked } = props;
    body = (
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" disabled={blocked || busy} onClick={() => props.onDecide(true)}>
          {labels.approve}
        </Button>
        {/* A reject with no note ends the job, so a reject always asks for a note first. */}
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => setNoting(true)}>
          {labels.reject}
        </Button>
      </div>
    );
  }

  return (
    <div
      role="group"
      aria-label={props.labels.bar}
      data-hardening-bar={props.mode}
      className={cn(
        "sticky bottom-0 z-10 border-t border-border/60 bg-background/95 px-4 py-3 text-start backdrop-blur",
        "pb-[max(0.75rem,env(safe-area-inset-bottom))]",
        props.className,
      )}
    >
      {body}
    </div>
  );
}
