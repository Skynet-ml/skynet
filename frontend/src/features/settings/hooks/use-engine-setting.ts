"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";

/**
 * A settings group that the local engine keeps. `shown` is false without the engine, and `value` is
 * null until the first answer. A change shows at once; a failed save puts the last saved value back.
 */
export function useEngineSetting<T>(group: string, method: string) {
  const [value, setValue] = React.useState<T | null>(null);
  const saved = React.useRef<T | null>(null);
  /** Counts the saves, so a read can tell that its answer is older than one of them. */
  const saves = React.useRef(0);
  const waiting = React.useRef(0);
  const last = React.useRef(0);
  const savedTurn = React.useRef(0);
  const read = React.useCallback(async () => {
    const before = saves.current;
    return { before, answer: await engineCall<T>(group, method) };
  }, [group, method]);
  const { shown, data, failed, refreshing, reload } = useEngineRead(read);
  React.useEffect(() => {
    if (data === null) return setValue(null);
    // The answer can be older than a change of the user.
    if (waiting.current > 0 || data.before !== saves.current) return;
    saved.current = data.answer;
    setValue(data.answer);
  }, [data]);
  const change = (next: T, save: () => Promise<T>) => {
    const turn = ++last.current;
    waiting.current += 1;
    setValue(next);
    const end = () => {
      waiting.current -= 1;
      // A newer change that still waits stays on the screen.
      if (turn === last.current || waiting.current === 0) setValue(saved.current);
    };
    return save().then(
      (answer) => {
        saves.current += 1;
        if (turn > savedTurn.current) {
          savedTurn.current = turn;
          saved.current = answer;
        }
        end();
        return true;
      },
      () => {
        end();
        toast.error(msg("settings.upkeep.save_failed"));
        return false;
      },
    );
  };
  return { shown, value, failed: failed && value === null, refreshing, reload, change };
}
