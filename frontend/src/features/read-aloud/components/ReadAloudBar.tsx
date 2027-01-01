"use client";

import { msg } from "@/shared/lib/messages";
import { Crosshair, Pause, Play, X, type Icon } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { READ_SPEEDS, type ReadSpeed, type ReadState } from "../types";

/** Above the composer while a reply is read: pause, the speed, the place in the chat, and stop. */
export function ReadAloudBar({
  state,
  speed,
  onPauseChange,
  onSpeed,
  onJump,
  onStop,
}: {
  state: Exclude<ReadState, "idle">;
  speed: ReadSpeed;
  onPauseChange: (paused: boolean) => void;
  onSpeed: (speed: ReadSpeed) => void;
  /** Scroll to the reply that is read. */
  onJump: () => void;
  onStop: () => void;
}) {
  const action = (label: string, Icon: Icon, onClick: () => void) => (
    <TooltipButton tooltip={label} side="top">
      <Button type="button" variant="ghost" size="icon-sm" aria-label={label} onClick={onClick}>
        <Icon className="size-4" aria-hidden="true" />
      </Button>
    </TooltipButton>
  );
  return (
    <div
      role="group"
      aria-label={msg("read_aloud.bar")}
      className="flex min-w-0 items-center gap-1 border border-border/60 bg-card px-1.5 py-1"
    >
      {state === "loading" ? (
        <span className="grid size-8 place-items-center text-muted-foreground">
          <Spinner now />
        </span>
      ) : state === "playing" ? (
        action(msg("read_aloud.pause"), Pause, () => onPauseChange(true))
      ) : (
        action(msg("read_aloud.resume"), Play, () => onPauseChange(false))
      )}
      <span role="status" className="min-w-0 flex-1 truncate text-sm">
        {msg(`read_aloud.state_${state}`)}
      </span>
      <Select value={String(speed)} onValueChange={(v) => onSpeed(Number(v) as ReadSpeed)}>
        <SelectTrigger size="sm" aria-label={msg("read_aloud.speed")} className={TOUCH_FIELD_SM}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {READ_SPEEDS.map((value) => (
            <SelectItem key={value} value={String(value)}>
              <span dir="ltr">{value}×</span>
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {action(msg("read_aloud.jump"), Crosshair, onJump)}
      {action(msg("read_aloud.stop"), X, onStop)}
    </div>
  );
}
