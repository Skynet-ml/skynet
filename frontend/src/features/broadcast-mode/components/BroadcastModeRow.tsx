"use client";

import { msg } from "@/shared/lib/messages";
import { EyeSlash } from "@/shared/ui/icons";
import { PrefSwitch } from "@/shared/ui/pref-rows";
import type { BroadcastModeRowProps } from "../types";


/** Covers private details on the screen, for a screen share or a recording. */
export function BroadcastModeRow({ on, onChange }: BroadcastModeRowProps) {
  return (
    <PrefSwitch
      icon={EyeSlash}
      label={msg("broadcast_mode.label")}
      description={msg("broadcast_mode.description")}
      checked={on}
      onChange={onChange}
    />
  );
}
