"use client";

import { screenText } from "@/shared/lib/screen-texts";
import { Play, SpeakerHigh, Square } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import type { ReadState } from "../types";

/** The read-aloud action of one reply. It starts, resumes or stops the reading of that reply. */
export function ReadAloudButton({
  state,
  onStart,
  onResume,
  onStop,
}: {
  state: ReadState;
  onStart: () => void;
  onResume: () => void;
  onStop: () => void;
}) {
  const label = screenText("read_aloud")(`button_${state}`);
  const Icon = { idle: SpeakerHigh, loading: null, playing: Square, paused: Play }[state];
  return (
    <TooltipButton tooltip={label} side="top">
      <Button
        type="button"
        variant="ghost"
        size="icon-xs"
        aria-label={label}
        className="text-muted-foreground"
        onClick={{ idle: onStart, loading: onStop, playing: onStop, paused: onResume }[state]}
      >
        {Icon ? (
          <Icon className="size-3.5" aria-hidden="true" />
        ) : (
          <Spinner now className="size-3.5" />
        )}
      </Button>
    </TooltipButton>
  );
}
