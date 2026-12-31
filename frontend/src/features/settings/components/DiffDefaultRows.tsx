"use client";

import { setDevicePrefs, useDevicePrefs, type DevicePrefs } from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";
import { EyeSlash, File, Palette } from "@/shared/ui/icons";

import { PrefSelect, PrefSwitch } from "./PrefRows";

/** How the changes of a chat open: the white space, the files that are open, and the colors. */
export function DiffDefaultRows() {
  const prefs = useDevicePrefs();
  return (
    <>
      <PrefSwitch
        icon={EyeSlash}
        label={msg("settings.code.diff_space")}
        description={msg("settings.code.diff_space.description")}
        checked={prefs.diffHideSpace}
        onChange={(diffHideSpace) => setDevicePrefs({ diffHideSpace })}
      />
      <PrefSelect<DevicePrefs["diffFiles"]>
        icon={File}
        label={msg("settings.code.diff_files")}
        description={msg("settings.code.diff_files.description")}
        value={prefs.diffFiles}
        options={[
          { value: "auto", label: msg("settings.code.diff_files.auto") },
          { value: "open", label: msg("settings.code.diff_files.open") },
          { value: "closed", label: msg("settings.code.diff_files.closed") },
        ]}
        onChange={(diffFiles) => setDevicePrefs({ diffFiles })}
      />
      <PrefSelect<DevicePrefs["diffHues"]>
        icon={Palette}
        label={msg("settings.code.diff_hues")}
        description={msg("settings.code.diff_hues.description")}
        value={prefs.diffHues}
        options={[
          { value: "red-green", label: msg("settings.code.diff_hues.red_green") },
          { value: "blue-orange", label: msg("settings.code.diff_hues.blue_orange") },
        ]}
        onChange={(diffHues) => setDevicePrefs({ diffHues })}
      />
    </>
  );
}
