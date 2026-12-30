"use client";

import { PrefSelect, PrefSwitch } from "@/shared/ui/pref-rows";
import { msg } from "@/shared/lib/messages";
import { Code, Gauge, Play, SpeakerHigh, Square } from "@/shared/ui/icons";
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
import { cn } from "@/shared/lib/utils";
import { READ_SPEEDS, type ReadAloudSettingsValue, type SystemVoice } from "../types";

const DEFAULT = "default";

/** The rows of the Chat settings tab. */
export function ReadAloudSettings({
  settings,
  voices,
  sampling,
  onChange,
  onSample,
}: {
  settings: ReadAloudSettingsValue;
  voices: SystemVoice[];
  /** The short sample of the voice plays now. */
  sampling: boolean;
  onChange: (change: Partial<ReadAloudSettingsValue>) => void;
  /** Start or stop the sample. */
  onSample: (play: boolean) => void;
}) {
  const names = [{ id: DEFAULT, name: msg("read_aloud.voice_default") }, ...voices];
  const sample = msg(sampling ? "read_aloud.sample_stop" : "read_aloud.sample");
  return (
    <>
      <PrefSwitch
        icon={SpeakerHigh}
        label={msg("read_aloud.setting")}
        description={msg("read_aloud.setting_hint")}
        checked={settings.enabled}
        onChange={(enabled) => onChange({ enabled })}
      />
      {settings.enabled && (
        <>
          <SettingsRow icon={SpeakerHigh} label={msg("read_aloud.voice")} description={msg("read_aloud.voice_hint")}>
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
            <Select
              value={settings.voice ?? DEFAULT}
              onValueChange={(id) => onChange({ voice: id === DEFAULT ? null : id })}
            >
              <SelectTrigger
                size="sm"
                aria-label={msg("read_aloud.voice")}
                className={cn(TOUCH_FIELD_SM, SETTINGS_SELECT_CLASS, "flex-1 sm:flex-none")}
                widthFor={names.map(({ name }) => name)}
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {names.map(({ id, name }) => (
                  <SelectItem key={id} value={id}>
                    <bdi>{name}</bdi>
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </SettingsRow>
          <PrefSelect
            icon={Gauge}
            label={msg("read_aloud.speed")}
            description={msg("read_aloud.speed_hint")}
            value={String(settings.speed)}
            options={READ_SPEEDS.map((speed) => ({
              value: String(speed),
              // The two marks keep the sign after the number in Hebrew.
              label: `\u200e${speed}×\u200e`,
              icon: Gauge,
            }))}
            onChange={(value) =>
              onChange({ speed: READ_SPEEDS.find((speed) => String(speed) === value) ?? 1 })
            }
          />
          <PrefSwitch
            icon={Code}
            label={msg("read_aloud.skip_code")}
            description={msg("read_aloud.skip_code_hint")}
            checked={settings.skipCode}
            onChange={(skipCode) => onChange({ skipCode })}
          />
        </>
      )}
    </>
  );
}
