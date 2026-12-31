"use client";

import { isMac } from "@/shared/hooks/use-is-mac";
import {
  PROMPT_SIZE_MAX,
  PROMPT_SIZE_MIN,
  UI_SIZE_MAX,
  UI_SIZE_MIN,
  setDevicePrefs,
  useDevicePrefs,
} from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { TextT } from "@/shared/ui/icons";

import { FontRow } from "./FontRow";
import { PrefSwitch } from "./PrefRows";

// Offered until the browser lists the fonts of this device. Font names are not translated.
const TEXT_FONTS = [
  "Inter",
  "Helvetica Neue",
  "Avenir Next",
  "Arial",
  "Verdana",
  "Trebuchet MS",
  "Segoe UI",
  "Roboto",
  "Open Sans",
  "Georgia",
  "Times New Roman",
];

/** The fonts of the interface and of the message box, in the desktop app only. */
export function InterfaceFonts() {
  const prefs = useDevicePrefs();
  if (!isLocalMode()) return null;
  return (
    <>
      <FontRow
        label={msg("settings.fonts.interface")}
        description={msg("settings.fonts.interface.description")}
        sizeLabel={msg("settings.fonts.interface.size")}
        fontPref="uiFont"
        font={prefs.uiFont}
        size={prefs.uiSize}
        min={UI_SIZE_MIN}
        max={UI_SIZE_MAX}
        known={TEXT_FONTS}
        onSize={(uiSize) => setDevicePrefs({ uiSize })}
      />
      <FontRow
        label={msg("settings.fonts.prompt")}
        description={msg("settings.fonts.prompt.description")}
        sizeLabel={msg("settings.fonts.prompt.size")}
        fontPref="promptFont"
        font={prefs.promptFont}
        size={prefs.promptSize}
        min={PROMPT_SIZE_MIN}
        max={PROMPT_SIZE_MAX}
        known={TEXT_FONTS}
        onSize={(promptSize) => setDevicePrefs({ promptSize })}
      />
      {isMac() && (
        <PrefSwitch
          icon={TextT}
          label={msg("settings.fonts.smoothing")}
          description={msg("settings.fonts.smoothing.description")}
          checked={prefs.fontSmoothing}
          onChange={(fontSmoothing) => setDevicePrefs({ fontSmoothing })}
        />
      )}
    </>
  );
}
