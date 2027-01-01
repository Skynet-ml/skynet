"use client";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Play, SpeakerHigh, Square } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { SETTINGS_SELECT_CLASS, SettingsRow } from "@/shared/ui/settings-row";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";

/** The voice of one source, with a short sample of it. */
export function VoiceRow({
  hint,
  voices,
  value,
  sampling,
  onSample,
  onPick,
}: {
  hint?: string;
  voices: ReadonlyArray<{ id: string; name: string }>;
  value: string;
  /** The short sample of the voice plays now. */
  sampling: boolean;
  /** Start or stop the sample. */
  onSample: (play: boolean) => void;
  onPick: (id: string) => void;
}) {
  const sample = msg(sampling ? "read_aloud.sample_stop" : "read_aloud.sample");
  return (
    <SettingsRow icon={SpeakerHigh} label={msg("read_aloud.voice")} description={hint}>
      <TooltipButton tooltip={sample}>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          aria-label={sample}
          onClick={() => onSample(!sampling)}
        >
          {sampling ? (
            <Square className="size-4" aria-hidden="true" />
          ) : (
            <Play className="size-4" aria-hidden="true" />
          )}
        </Button>
      </TooltipButton>
      <Select value={value} onValueChange={onPick}>
        <SelectTrigger
          size="sm"
          aria-label={msg("read_aloud.voice")}
          className={cn(TOUCH_FIELD_SM, SETTINGS_SELECT_CLASS, "flex-1 sm:flex-none")}
          // Two voices can have the same name.
          widthFor={[...new Set(voices.map(({ name }) => name))]}
        >
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {voices.map(({ id, name }) => (
            <SelectItem key={id} value={id}>
              <bdi>{name}</bdi>
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </SettingsRow>
  );
}
