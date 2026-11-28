"use client";

import { useState } from "react";
import { formatBlackboxScore } from "@/shared/lib";
import type { SideImage } from "@/shared/lib/candidate-render";
import { formatMsg, msg } from "@/shared/lib/messages";
import { HelpTip } from "@/shared/ui/help-tip";
import { MessageMarkdown } from "@/shared/ui/agent/message-markdown";
import type { CaseStatus, NamedCaseScore } from "../lib/types";

/** The first part of a long text; "Show more" opens the rest. */
const CASE_TEXT_LINES = 40;

// Links stay text: a scorer can write any URL.
const NO_LINKS = () => false;

// Older runs let renders into the note as `key: "data:image/…;base64,…"`
// lines, and the note's character cap cut most of them mid-base64.
const IMAGE_LINE = /^[\w.-]+:\s*"?data:image\/[\w.+-]+;base64,[A-Za-z0-9+/=]*"?\s*$/;

/**
 * Take the data-URL image lines out of a scorer text.
 *
 * Args:
 *   text: The scorer text.
 *
 * Returns:
 *   The text without those lines, and how many lines it lost.
 */
export function stripImageLines(text: string): { text: string; dropped: number } {
  const lines = text.split("\n");
  const kept = lines.filter((line) => !IMAGE_LINE.test(line));
  return { text: kept.join("\n"), dropped: lines.length - kept.length };
}

const LABEL_CLASS = "text-[0.625rem] font-semibold uppercase tracking-wider text-muted-foreground";

/** One scorer result, as the scorer SDK returns it: `{score, feedback?, scores?}`. */
export interface CaseResultProps {
  /** The case's score; null or absent shows no score row. */
  score?: number | null;
  /** Whether a lower score is better. */
  minimize?: boolean;
  /** The scorer's text. */
  feedback?: string | null;
  /** The named scores, in the scorer's order. */
  scores?: Readonly<Record<string, NamedCaseScore>>;
  /** Set when the case failed; the failed box then holds the error and the feedback. */
  status?: CaseStatus | null;
  /** The scorer's error text; it shows whenever it is set, also next to a real score. */
  error?: string | null;
  images?: readonly SideImage[];
  /** Images left out of the event by its byte budget. */
  imagesDropped?: number;
  /** Named scores left out of the event by its cap of named scores. */
  scoresDropped?: number;
}

/** A scorer text through the chat renderer, cut to its first lines until the user opens it. */
function CaseText({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const lines = text.split("\n");
  const cut = !open && lines.length > CASE_TEXT_LINES;
  return (
    <div className="space-y-1">
      <MessageMarkdown
        content={cut ? lines.slice(0, CASE_TEXT_LINES).join("\n") : text}
        allowLink={NO_LINKS}
        className="max-w-[68ch] text-[11px] leading-relaxed text-foreground/90"
      />
      {cut ? (
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="text-[11px] font-medium text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
        >
          {msg("shared.agent.show_more")}
        </button>
      ) : null}
    </div>
  );
}

/** A scorer-attached image. */
export function RenderFigure({ image }: { image: { key: string; src: string } }) {
  return (
    <figure className="select-text overflow-hidden rounded-md border border-border/40 bg-background/60 p-3">
      <img
        src={image.src}
        alt={image.key}
        className="mx-auto max-h-[28rem] max-w-full object-contain"
      />
    </figure>
  );
}

/**
 * One case's scorer result in a fixed layout: the score, a failed state or
 * the feedback, the named scores, and the images. Nothing reads the text for
 * structure, so every scorer shows the same way.
 */
export function CaseResult({
  score = null,
  minimize = false,
  feedback = null,
  scores = {},
  status = null,
  error = null,
  images = [],
  imagesDropped = 0,
  scoresDropped = 0,
}: CaseResultProps) {
  const named = Object.entries(scores);
  const note = stripImageLines(feedback ?? "");
  const text = note.text.trim() ? note.text : null;
  const dropped = imagesDropped + note.dropped;
  const errorText = error?.trim() ? error : null;
  const empty =
    status === null &&
    errorText === null &&
    text === null &&
    named.length === 0 &&
    images.length === 0 &&
    dropped === 0 &&
    scoresDropped === 0;
  return (
    <div className="space-y-3">
      {score !== null ? (
        <div className="flex items-baseline gap-1.5">
          <span className={LABEL_CLASS}>{msg("trajectory.minibatch.score_label")}</span>
          <span
            className="font-mono text-[15px] font-semibold leading-none tabular-nums text-foreground"
            dir="ltr"
          >
            {formatBlackboxScore(score)}
          </span>
          {minimize ? (
            <span className="text-[10px] text-muted-foreground">
              {msg("trajectory.blackbox.cases.lower_is_better")}
            </span>
          ) : null}
        </div>
      ) : null}

      {/* A failed [run] entry sends its reason as feedback with no error, and a
          scorer can send an error next to a real score, so the box shows both. */}
      {status !== null || errorText !== null ? (
        <div className="space-y-1 rounded-md border border-[var(--danger)]/30 bg-[var(--danger-dim)] px-2.5 py-2">
          {status !== null ? (
            <div className="text-[11px] font-semibold text-[var(--danger)]">
              {msg(status === "run_failed" ? "trajectory.case.run_failed" : "trajectory.case.metric_error")}
            </div>
          ) : null}
          {errorText !== null ? <CaseText text={errorText} /> : null}
          {status !== null && text !== null && text.trim() !== errorText?.trim() ? <CaseText text={text} /> : null}
        </div>
      ) : null}
      {status === null && text !== null ? (
        <div className="space-y-1">
          <HelpTip text={msg("trajectory.minibatch.scorer_feedback_label.explain")}>
            <div className={LABEL_CLASS}>{msg("trajectory.minibatch.scorer_feedback_label")}</div>
          </HelpTip>
          <CaseText text={text} />
        </div>
      ) : null}

      {named.length > 0 ? (
        <div className="space-y-1">
          <div className={LABEL_CLASS}>{msg("trajectory.blackbox.cases.parts_label")}</div>
          <ul className="m-0 list-none divide-y divide-border/30 overflow-hidden rounded-md border border-border/50 p-0">
            {named.map(([name, part]) => (
              <li key={name} className="px-2.5 py-1.5">
                <div className="flex items-baseline justify-between gap-3">
                  <span className="min-w-0 break-all font-mono text-[11px] text-foreground" dir="ltr">
                    {name}
                  </span>
                  <span className="inline-flex shrink-0 items-baseline gap-1.5">
                    {part.direction === "minimize" ? (
                      <span className="text-[10px] text-muted-foreground">
                        {msg("trajectory.blackbox.cases.lower_is_better")}
                      </span>
                    ) : null}
                    <span
                      className="font-mono text-[12px] font-semibold tabular-nums text-foreground"
                      dir="ltr"
                    >
                      {formatBlackboxScore(part.score)}
                    </span>
                  </span>
                </div>
                {part.feedback.trim() ? (
                  <div className="mt-0.5">
                    <CaseText text={part.feedback} />
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {scoresDropped > 0 ? (
        <p className="m-0 text-[10px] italic text-muted-foreground">
          {formatMsg("trajectory.blackbox.cases.scores_dropped", { n: scoresDropped })}
        </p>
      ) : null}

      {images.length > 0 ? (
        <div className="space-y-1">
          <div className={LABEL_CLASS}>{msg("trajectory.blackbox.cases.renders_label")}</div>
          <ul
            className="m-0 flex snap-x list-none gap-2 overflow-x-auto p-0 pb-1"
            aria-label={msg("trajectory.blackbox.cases.renders_label")}
          >
            {images.map((image) => (
              <li key={image.key} className="max-w-full shrink-0 snap-start">
                <RenderFigure image={image} />
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {dropped > 0 ? (
        <p className="m-0 text-[10px] italic text-muted-foreground">
          {formatMsg("trajectory.blackbox.cases.renders_dropped", { n: dropped })}
        </p>
      ) : null}

      {empty ? (
        <div className="text-[11px] italic text-muted-foreground">
          {msg("trajectory.blackbox.cases.no_feedback")}
        </div>
      ) : null}
    </div>
  );
}
