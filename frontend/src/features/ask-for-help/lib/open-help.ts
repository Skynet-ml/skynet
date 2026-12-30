import type { HelpKind } from "../types";

const OPEN_HELP_EVENT = "skynet:open-help";

/** Open the help dialog from a menu or the search. HelpHost answers. */
export function openHelp(kind: HelpKind): void {
  window.dispatchEvent(new CustomEvent<HelpKind>(OPEN_HELP_EVENT, { detail: kind }));
}

/** Run `open` at each {@link openHelp} call. Returns the function that stops it. */
export function onOpenHelp(open: (kind: HelpKind) => void): () => void {
  const listen = (event: Event) => open((event as CustomEvent<HelpKind>).detail);
  window.addEventListener(OPEN_HELP_EVENT, listen);
  return () => window.removeEventListener(OPEN_HELP_EVENT, listen);
}
