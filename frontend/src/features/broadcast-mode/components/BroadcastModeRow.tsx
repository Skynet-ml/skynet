"use client";

import { screenText } from "@/shared/lib/screen-texts";
import { EyeSlash } from "@/shared/ui/icons";
import { PrefSwitch } from "@/shared/ui/pref-rows";
import type { BroadcastModeRowProps } from "../types";

const text = screenText("broadcast_mode");

/** Covers private details on the screen, for a screen share or a recording. */
export function BroadcastModeRow({ on, onChange }: BroadcastModeRowProps) {
  return (
    <PrefSwitch
      icon={EyeSlash}
      label={text("label")}
      description={text("description")}
      checked={on}
      onChange={onChange}
    />
  );
}
