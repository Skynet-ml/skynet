import * as React from "react";

/**
 * Asks the user a question that can stay open for a long time, such as for a folder. The answer belongs to `target`: the
 * chat and the value that it changes. When `target` changes or the component leaves the page, `signal` ends the question,
 * and the answer is null. So a late answer never replaces a newer choice, and never goes to another chat.
 */
export function useLiveAnswer(target = ""): <T>(ask: (signal: AbortSignal) => Promise<T | null>) => Promise<T | null> {
  const live = React.useRef<AbortSignal | null>(null);
  React.useLayoutEffect(() => {
    const question = new AbortController();
    live.current = question.signal;
    return () => question.abort();
  }, [target]);
  return React.useCallback(async (ask) => {
    const signal = live.current;
    if (!signal || signal.aborted) return null;
    try {
      const answer = await ask(signal);
      return signal.aborted ? null : answer;
    } catch (error) {
      if (signal.aborted) return null;
      throw error;
    }
  }, []);
}
