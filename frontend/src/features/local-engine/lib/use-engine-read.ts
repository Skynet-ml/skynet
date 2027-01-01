import { useCallback, useEffect, useRef, useState } from "react";

import { useTabActive } from "@/shared/hooks/use-tab-active";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { EngineError, engineStatus } from "./client";

const START_WAIT_MS = 2_000;

/**
 * Reads one answer of the engine while the component shows, and again each `everyMs`. `read` must keep its identity.
 *
 * `shown` is false outside the Mac app, while the engine is off, and when this computer cannot give the answer.
 * An engine that starts is still loading, not failed.
 * While `open` is false nobody sees the answer: nothing is read, and the last answer stays.
 */
export function useEngineRead<T>(read: (fresh: boolean) => Promise<T>, everyMs?: number, open = true) {
  const active = useTabActive();
  const [{ shown, data, failed }, setState] = useState<{
    shown: boolean;
    data: T | null;
    failed: boolean;
  }>({ shown: false, data: null, failed: false });
  const [refreshing, setRefreshing] = useState(false);
  const known = useRef(false);
  const latest = useRef(0);

  /** Gives the wait before the next read, or null when there is none. */
  const load = useCallback(
    async (fresh: boolean): Promise<number | null> => {
      const turn = ++latest.current;
      const next = everyMs ?? null;
      try {
        // Before the first answer, so a switched-off engine never shows a skeleton.
        if (!known.current) {
          if ((await engineStatus()).state === "off") return null;
          known.current = true;
          setState((state) => ({ ...state, shown: true }));
        }
        const answer = await read(fresh);
        if (turn === latest.current) setState({ shown: true, data: answer, failed: false });
        return next;
      } catch (error) {
        const { code, reason } =
          error instanceof EngineError ? error : { code: "", reason: undefined };
        if (reason === "starting") return START_WAIT_MS;
        const gone = reason === "off" || code === "unsupported";
        if (turn === latest.current)
          setState((state) =>
            gone
              ? { shown: false, data: null, failed: false }
              : { ...state, shown: true, failed: true },
          );
        return gone ? null : next;
      }
    },
    [read, everyMs],
  );

  // A read that the user asks for goes on in the same loop, so an engine that starts is read again.
  const loop = useRef<((fresh: boolean) => Promise<void>) | null>(null);
  useEffect(() => {
    if (!active || !open || !isLocalMode()) return;
    let ended = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const turn = async (fresh: boolean) => {
      const wait = await load(fresh);
      if (ended || wait === null) return;
      clearTimeout(timer);
      timer = setTimeout(() => void turn(false), wait);
    };
    loop.current = turn;
    void turn(false);
    return () => {
      ended = true;
      loop.current = null;
      clearTimeout(timer);
    };
  }, [active, open, load]);

  const reload = useCallback(
    async (fresh = false) => {
      setRefreshing(true);
      await (loop.current ?? load)(fresh);
      setRefreshing(false);
    },
    [load],
  );
  return { shown, data, failed, refreshing, reload };
}
