"use client";

import * as React from "react";

import { useIsMac } from "@/shared/hooks/use-is-mac";
import { keyLabels, pauseKeys } from "@/shared/lib/key-rules";
import { formatMsg, msg } from "@/shared/lib/messages";
import { Input } from "@/shared/ui/primitives/input";
import { recordedKeys } from "../lib/recorded-keys";

/** The field for the keys of a project action: a press fills it, and Backspace empties it. */
export function ActionKeysField({
  id,
  keys,
  takenBy,
  onChange,
}: {
  id: string;
  keys: string | null;
  /** What already uses these keys, or null. */
  takenBy: (keys: string) => string | null;
  onChange: (keys: string | null) => void;
}) {
  const mac = useIsMac();
  const [problem, setProblem] = React.useState<string | null>(null);
  // A field that goes away with the focus gets no blur.
  React.useEffect(() => () => pauseKeys(false), []);

  const press = (event: React.KeyboardEvent) => {
    const bare = !event.metaKey && !event.ctrlKey && !event.altKey && !event.shiftKey;
    // Tab leaves the field, and Esc closes the dialog.
    if (event.key === "Tab" || (bare && event.key === "Escape")) return;
    event.preventDefault();
    event.stopPropagation();
    if (bare && (event.key === "Backspace" || event.key === "Delete")) {
      setProblem(null);
      return onChange(null);
    }
    const next = recordedKeys(event.nativeEvent);
    if (next === null) return;
    const owner = next && takenBy(next);
    if (next === false) return setProblem(msg("keybindings.refused"));
    if (owner) return setProblem(formatMsg("snap_shot.shortcut_conflict", { name: owner }));
    setProblem(null);
    onChange(next);
  };

  return (
    <>
      <Input
        id={id}
        dir={keys ? "ltr" : undefined}
        readOnly
        value={keys ? keyLabels(keys, mac).join(" ") : ""}
        placeholder={msg("snap_shot.shortcut_press")}
        aria-describedby={`${id}-hint`}
        onFocus={() => pauseKeys(true)}
        onBlur={() => {
          pauseKeys(false);
          setProblem(null);
        }}
        onKeyDown={press}
      />
      <p id={`${id}-hint`} aria-live="polite" className="text-xs text-muted-foreground">
        {problem ?? msg("project_actions.shortcut_hint")}
      </p>
    </>
  );
}
