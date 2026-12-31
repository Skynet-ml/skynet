"use client";

import * as React from "react";

import { OWN_FONT, setDevicePrefs } from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";
import { deviceFonts, fontInstalled, quoteFont } from "@/shared/lib/own-fonts";
import { cn } from "@/shared/lib/utils";
import { TextT } from "@/shared/ui/icons";
import { NumberInput } from "@/shared/ui/number-input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { SETTINGS_SELECT_CLASS, SettingsRow } from "@/shared/ui/settings-row";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";

const DEFAULT_FONT = "default";

/** One area of the app: its font and its text size, saved on this device. */
export function FontRow({
  label,
  description,
  sizeLabel,
  fontPref,
  font,
  size,
  min,
  max,
  known,
  onSize,
}: {
  label: string;
  description: string;
  sizeLabel: string;
  fontPref: "uiFont" | "promptFont" | "terminalFont";
  /** The saved font name; empty is the app's own. */
  font: string;
  size: number;
  min: number;
  max: number;
  /** Common fonts to offer when the browser does not list the ones of this device. */
  known: readonly string[];
  onSize: (size: number) => void;
}) {
  const [found, setFound] = React.useState<readonly string[]>([]);
  // Measuring needs a canvas, so it runs after mount.
  React.useEffect(() => setFound(known.filter(fontInstalled)), [known]);
  const names = font && !found.includes(font) ? [font, ...found] : found;
  const loadAll = () =>
    void deviceFonts().then((all) => {
      const usable = all.filter((name) => OWN_FONT.test(name));
      if (usable.length > 0) setFound(usable);
    });

  return (
    <SettingsRow icon={TextT} label={label} description={description}>
      <span className="flex flex-wrap items-center gap-2">
        <Select
          value={font || DEFAULT_FONT}
          onOpenChange={(open) => open && loadAll()}
          onValueChange={(name) => setDevicePrefs({ [fontPref]: name === DEFAULT_FONT ? "" : name })}
        >
          <SelectTrigger
            size="sm"
            aria-label={label}
            className={cn(TOUCH_FIELD_SM, SETTINGS_SELECT_CLASS, "sm:w-44")}
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={DEFAULT_FONT}>{msg("settings.code.font.default")}</SelectItem>
            {names.map((name) => (
              <SelectItem key={name} value={name}>
                <span style={{ fontFamily: quoteFont(name) }}>{name}</span>
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <NumberInput
          size="sm"
          min={min}
          max={max}
          step={1}
          value={size}
          aria-label={sizeLabel}
          onChange={onSize}
          className="w-24"
        />
        <span className="text-xs text-muted-foreground">{msg("settings.code.size.px")}</span>
      </span>
    </SettingsRow>
  );
}
