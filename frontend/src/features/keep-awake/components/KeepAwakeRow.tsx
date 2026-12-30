"use client";

import { screenText } from "@/shared/lib/screen-texts";
import { Moon } from "@/shared/ui/icons";
import { PrefSwitch } from "@/shared/ui/pref-rows";
import type { KeepAwakeRowProps } from "../types";

const text = screenText("keep_awake");

/** Stops the computer from going to sleep while a chat works. */
export function KeepAwakeRow({ on, onChange }: KeepAwakeRowProps) {
  return (
    <PrefSwitch
      icon={Moon}
      label={text("label")}
      description={text("description")}
      checked={on}
      onChange={onChange}
    />
  );
}
