import * as React from "react";

/**
 * Asks the user a question that can stay open for a long time, such as for a folder. The answer belongs to `target`: the
 * chat and the value that it changes. When `target` changes, a newer question starts or the component leaves the page,
 * `signal` ends the question, and the answer is null. So a late answer never replaces a newer choice, and never goes to another chat.
 */
export function useLiveAnswer(target = ""): <T>(ask: (signal: AbortSignal) => Promise<T | null>) => Promise<T | null> {
  // The newest question. It is null while the component is not on the page.
  const live = React.useRef<AbortController | null>(null);
  React.useLayoutEffect(() => {
    live.current = new AbortController();
    return () => {
      live.current?.abort();
      live.current = null;
    };
  }, [target]);
  return React.useCallback(async (ask) => {
    if (!live.current) return null;
    live.current.abort();
    const { signal } = (live.current = new AbortController());
    try {
      const answer = await ask(signal);
      return signal.aborted ? null : answer;
    } catch (error) {
      if (signal.aborted) return null;
      throw error;
    }
  }, []);
}
