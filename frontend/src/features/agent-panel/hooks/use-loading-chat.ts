"use client";

import * as React from "react";

/**
 * The saved chat that loads now. The user can go on to another chat, a new chat or the setup
 * while the server answers, so a late answer must ask first if its chat is still the one to show.
 *
 * Args:
 *   inSetup: The setup's chat is on view, so no other chat may take its place.
 */
export function useLoadingChat(inSetup: boolean) {
  const [loadingChat, setLoadingChat] = React.useState<string | null>(null);
  const current = React.useRef<string | null>(null);
  const mark = React.useCallback((id: string | null) => {
    current.current = id;
    setLoadingChat(id);
  }, []);
  /** End the load of `id`; false when another load or another chat took its place. */
  const finishLoad = React.useCallback(
    (id: string) => {
      if (current.current !== id) return false;
      mark(null);
      return true;
    },
    [mark],
  );
  const dropLoad = React.useCallback(() => mark(null), [mark]);
  React.useEffect(() => {
    if (inSetup) dropLoad();
  }, [inSetup, dropLoad]);
  return { loadingChat, startLoad: mark as (id: string) => void, finishLoad, dropLoad };
}
