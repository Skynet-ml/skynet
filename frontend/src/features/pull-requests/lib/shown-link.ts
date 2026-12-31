import * as React from "react";

const listeners = new Set<(link: string) => void>();

/** Go to the place of a link again when its pull request is already on screen with that link. */
export function showLinkAgain(link: string): void {
  for (const tell of listeners) tell(link);
}

/** Counts how many times the user opened the same link again. */
export function useLinkTurn(link: string): number {
  const [turn, setTurn] = React.useState(0);
  React.useEffect(() => {
    const tell = (next: string) => next === link && setTurn((n) => n + 1);
    listeners.add(tell);
    return () => {
      listeners.delete(tell);
    };
  }, [link]);
  return turn;
}
