"use client";

import { msg } from "@/shared/lib/messages";
import {
  AppWindow,
  ArrowCounterClockwise,
  SlidersHorizontal,
  SpeakerHigh,
} from "@/shared/ui/icons";
import { PrefSelect, PrefSwitch } from "@/shared/ui/pref-rows";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import {
  DEFAULT_ACCESSIBILITY,
  type AccessibilityRowsProps,
  type AccessibilitySettings,
  type Announcements,
} from "../types";


const ANNOUNCEMENTS: Announcements[] = ["status", "messages", "everything"];

function ContrastControl({
  value,
  onChange,
}: {
  value: AccessibilitySettings["contrast"];
  onChange: (contrast: number) => void;
}) {
  return (
    <div className="flex w-full items-center gap-2 sm:w-60">
      <input
        type="range"
        min={50}
        max={200}
        step={10}
        value={value}
        aria-label={msg("accessibility.contrast")}
        aria-valuetext={`${value}%`}
        onChange={(event) => onChange(Number(event.target.value))}
        className="h-11 min-w-0 flex-1 cursor-pointer accent-primary-fill outline-none focus-visible:ring-2 focus-visible:ring-ring sm:h-8"
      />
      <output className="min-w-10 text-end text-sm tabular-nums">{`${value}%`}</output>
      <TooltipButton tooltip={msg("accessibility.contrast_reset")}>
        <Button
          variant="ghost"
          size="icon-sm"
          className="text-muted-foreground hover:text-foreground disabled:invisible"
          aria-label={msg("accessibility.contrast_reset")}
          disabled={value === DEFAULT_ACCESSIBILITY.contrast}
          onClick={() => onChange(DEFAULT_ACCESSIBILITY.contrast)}
        >
          <ArrowCounterClockwise aria-hidden />
        </Button>
      </TooltipButton>
    </div>
  );
}

/** What a screen reader says, the window title, and contrast. Reduced motion is on the Account tab. */
export function AccessibilityRows({ settings, onChange }: AccessibilityRowsProps) {
  return (
    <>
      <PrefSelect
        icon={SpeakerHigh}
        label={msg("accessibility.announcements")}
        description={settings ? msg(`accessibility.hint_${settings.announcements}`) : undefined}
        value={settings?.announcements ?? null}
        options={ANNOUNCEMENTS.map((value) => ({ value, label: msg(`accessibility.announcements_${value}`) }))}
        onChange={(announcements) => onChange({ announcements })}
      />
      <SettingsRow
        icon={SlidersHorizontal}
        label={msg("accessibility.contrast")}
        description={msg("accessibility.contrast_description")}
      >
        {settings ? (
          <ContrastControl
            value={settings.contrast}
            onChange={(contrast) => onChange({ contrast })}
          />
        ) : (
          <Bone className="h-8 w-full sm:w-60" />
        )}
      </SettingsRow>
      <PrefSwitch
        icon={AppWindow}
        label={msg("accessibility.window_title")}
        description={msg("accessibility.window_title_description")}
        checked={settings?.statusInWindowTitle ?? null}
        onChange={(statusInWindowTitle) => onChange({ statusInWindowTitle })}
      />
    </>
  );
}
