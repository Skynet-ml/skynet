"use client";

import { msg } from "@/shared/lib/messages";
import { Moon } from "@/shared/ui/icons";
import { PrefSwitch } from "@/shared/ui/pref-rows";
import type { KeepAwakeRowProps } from "../types";


/** Stops the computer from going to sleep while a chat works. */
export function KeepAwakeRow({ on, onChange }: KeepAwakeRowProps) {
  return (
    <PrefSwitch
      icon={Moon}
      label={msg("keep_awake.label")}
      description={msg("keep_awake.description")}
      checked={on}
      onChange={onChange}
    />
  );
}
