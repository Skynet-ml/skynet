"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { useEngineRead } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";

/**
 * Rules that the engine keeps. A change shows at once, as `preview` gives it; a failed save puts the last saved
 * rules back, and `change` then gives false. `read` must keep its identity. `value` is null until the first answer.
 */
export function useSavedRules<S, C>(
  read: () => Promise<S>,
  preview: (now: S, change: C) => S,
  save: (change: C) => Promise<S>,
) {
  const { shown, data, failed, refreshing, reload } = useEngineRead(read);
  const [value, setValue] = React.useState<S | null>(null);
  const saved = React.useRef<S | null>(null);
  const saves = React.useRef<Promise<unknown>>(Promise.resolve());
  const waiting = React.useRef(0);
  React.useEffect(() => {
    // An answer from before a change must not undo it. The save gives the newer one.
    if (data === null || waiting.current) return;
    saved.current = data;
    setValue(data);
  }, [data]);
  const change = (next: C): Promise<boolean> => {
    if (value === null) return Promise.resolve(false);
    setValue((now) => (now === null ? now : preview(now, next)));
    waiting.current++;
    // One after the other, so an early answer does not undo a later change.
    const result = saves.current.then(async () => {
      let answer = saved.current;
      let refused = false;
      try {
        answer = await save(next);
      } catch {
        refused = true;
      }
      saved.current = answer;
      if (--waiting.current === 0) setValue(answer);
      if (refused) toast.error(msg("settings.upkeep.save_failed"));
      return !refused;
    });
    saves.current = result;
    return result;
  };
  return { shown, value, failed: failed && value === null, refreshing, reload, change };
}
