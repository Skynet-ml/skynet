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
  const current = React.useRef<{ load: number; id: string } | null>(null);
  const lastLoad = React.useRef(0);
  /** Start a load of `id` and return its number: one chat can load again before its first answer. */
  const startLoad = React.useCallback((id: string) => {
    const load = ++lastLoad.current;
    current.current = { load, id };
    setLoadingChat(id);
    return load;
  }, []);
  const isLoading = React.useCallback((id: string) => current.current?.id === id, []);
  const dropLoad = React.useCallback(() => {
    current.current = null;
    setLoadingChat(null);
  }, []);
  /** End the load with this number; false when a newer load or another chat took its place. */
  const finishLoad = React.useCallback(
    (load: number) => {
      if (current.current?.load !== load) return false;
      dropLoad();
      return true;
    },
    [dropLoad],
  );
  React.useEffect(() => {
    if (inSetup) dropLoad();
  }, [inSetup, dropLoad]);
  return { loadingChat, startLoad, isLoading, finishLoad, dropLoad };
}
