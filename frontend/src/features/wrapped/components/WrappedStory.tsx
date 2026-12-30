"use client";

import { useReducedMotion } from "motion/react";
import { useEffect, useRef, useState } from "react";

import { getActiveDir } from "@/shared/lib/runtime-locale";
import { screenText } from "@/shared/lib/screen-texts";
import { ArrowClockwise, CaretLeft, CaretRight, Pause, Play } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/shared/ui/primitives/dialog";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { slidesOf } from "../lib/slides";
import type { WrappedReport } from "../types";
import { Finale } from "./Finale";
import { Slide } from "./Slide";

const SLIDE_MS = 7000;
/** A shorter move of the finger is a tap or a scroll. */
const SWIPE_PX = 44;

interface StoryProps {
  report: WrappedReport;
  onClose: () => void;
}

/** One mark for each slide. The mark of this slide fills, then the next slide comes. */
function Progress({
  count,
  at,
  playing,
  onDone,
}: {
  count: number;
  at: number;
  playing: boolean;
  onDone: () => void;
}) {
  const fill = useRef<HTMLSpanElement>(null);
  const animation = useRef<Animation | null>(null);
  const done = useRef(onDone);
  useEffect(() => {
    done.current = onDone;
  }, [onDone]);
  useEffect(() => {
    if (!fill.current || at === count - 1) return undefined;
    const run = fill.current.animate([{ width: "0%" }, { width: "100%" }], SLIDE_MS);
    run.pause();
    run.onfinish = () => done.current();
    animation.current = run;
    return () => {
      animation.current = null;
      run.cancel();
    };
  }, [at, count]);
  useEffect(() => {
    if (playing) animation.current?.play();
    else animation.current?.pause();
  }, [playing, at]);
  return (
    <div aria-hidden="true" className="flex gap-1 pe-10">
      {Array.from({ length: count }, (_, i) => (
        <span key={i} className="h-0.5 flex-1 bg-muted-foreground/25">
          <span
            ref={i === at ? fill : undefined}
            className="block h-full bg-primary"
            style={{ width: i < at || at === count - 1 ? "100%" : "0%" }}
          />
        </span>
      ))}
    </div>
  );
}

function Story({ report, onClose }: StoryProps) {
  const text = screenText("wrapped");
  const reduced = useReducedMotion();
  const slides = slidesOf(report);
  const last = slides.length - 1;
  const [at, setAt] = useState(0);
  const [playing, setPlaying] = useState(!reduced);
  const touch = useRef<{ x: number; y: number } | null>(null);
  const id = slides[at] ?? "finale";
  const rtl = getActiveDir() === "rtl";
  const step = (by: number) => setAt((now) => Math.min(last, Math.max(0, now + by)));
  const replay = () => {
    setAt(0);
    setPlaying(!reduced);
  };
  /** A move to the end side of the page goes forward in both writing directions. */
  const move = (toRight: boolean) => step(toRight === rtl ? -1 : 1);

  return (
    <div
      className="flex min-h-[30rem]! touch-pan-y flex-col gap-6 outline-none"
      tabIndex={-1}
      data-slide={id}
      onKeyDown={(event) => {
        if (event.metaKey || event.ctrlKey || event.altKey) return;
        if (event.key === "ArrowRight" || event.key === "ArrowLeft")
          move(event.key === "ArrowRight");
        else if (event.key === " " && !(event.target as Element).closest("button"))
          setPlaying((now) => !now);
        else return;
        event.preventDefault();
      }}
      onPointerDown={(event) => {
        touch.current =
          event.pointerType === "touch" ? { x: event.clientX, y: event.clientY } : null;
      }}
      onPointerUp={(event) => {
        const from = touch.current;
        touch.current = null;
        if (!from) return;
        const x = event.clientX - from.x;
        if (Math.abs(x) > SWIPE_PX && Math.abs(x) > Math.abs(event.clientY - from.y)) move(x < 0);
      }}
    >
      <Progress count={slides.length} at={at} playing={playing} onDone={() => step(1)} />
      <div
        key={id}
        aria-live={playing ? "off" : "polite"}
        className="flex flex-1 animate-in items-center fade-in-0 duration-200 motion-reduce:animate-none"
      >
        {id === "finale" ? <Finale report={report} /> : <Slide id={id} report={report} />}
      </div>
      <div className="flex items-center justify-between gap-2">
        <Button variant="ghost" onClick={() => (at === 0 ? onClose() : step(-1))}>
          <CaretRight className="ltr:hidden" aria-hidden="true" />
          <CaretLeft className="rtl:hidden" aria-hidden="true" />
          {text(at === 0 ? "close" : "back")}
        </Button>
        <span className="flex items-center gap-1 text-xs text-muted-foreground tabular-nums">
          {text("place", { at: at + 1, count: slides.length })}
          {at < last && (
            <TooltipButton tooltip={text(playing ? "pause" : "play")}>
              <Button
                size="icon-sm"
                variant="ghost"
                aria-label={text(playing ? "pause" : "play")}
                onClick={() => setPlaying(!playing)}
              >
                {playing ? <Pause aria-hidden="true" /> : <Play aria-hidden="true" />}
              </Button>
            </TooltipButton>
          )}
        </span>
        {at === last ? (
          <Button variant="outline" onClick={replay}>
            <ArrowClockwise aria-hidden="true" />
            {text("replay")}
          </Button>
        ) : (
          <Button onClick={() => step(1)}>
            {text("next")}
            <CaretLeft className="ltr:hidden" aria-hidden="true" />
            <CaretRight className="rtl:hidden" aria-hidden="true" />
          </Button>
        )}
      </div>
    </div>
  );
}

/** The year as a story of slides that go on by themselves. */
export function WrappedStory({
  report,
  open,
  onOpenChange,
}: {
  report: WrappedReport;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const text = screenText("wrapped");
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl">
        <DialogTitle className="sr-only">{text("name", { year: report.year })}</DialogTitle>
        <DialogDescription className="sr-only">{text("about")}</DialogDescription>
        <Story report={report} onClose={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}
