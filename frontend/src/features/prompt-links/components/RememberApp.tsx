"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { CheckboxIndicator } from "@/shared/ui/select-checkbox";
import { opensApp, rememberApp } from "../remember-app";

/**
 * The box that lets the next link open the app at once. A tick alone opens nothing, and it counts only
 * after the user opened the app: a user who ticks it and leaves made no choice.
 */
export function RememberApp({ opened }: { opened: boolean }) {
  const [checked, setChecked] = React.useState(opensApp);
  const [chosen] = React.useState(opensApp);
  React.useEffect(() => rememberApp(checked && (opened || chosen)), [checked, opened, chosen]);
  return (
    <label className="group flex cursor-pointer items-start gap-2 text-sm">
      <input
        type="checkbox"
        className="peer sr-only"
        checked={checked}
        onChange={(event) => setChecked(event.target.checked)}
      />
      <CheckboxIndicator checked={checked} />
      <span className="min-w-0">
        <span className="block">{msg("prompt_links.remember")}</span>
        <span className="block text-xs text-muted-foreground">{msg("prompt_links.remember_hint")}</span>
      </span>
    </label>
  );
}
