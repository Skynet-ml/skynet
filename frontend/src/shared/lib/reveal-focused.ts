/**
 * Bring a row that gets the keyboard focus clear of the edge fade of its list.
 * The browser leaves a row alone that is only partly out of view.
 */
export function revealFocused({ target }: Pick<FocusEvent, "target">): void {
  const row = target as HTMLElement;
  if (!row.matches?.(":focus-visible") || !row.parentElement?.closest('[class*="edge-fade-"]')) return;
  row.scrollIntoView({ block: "nearest", inline: "nearest" });
}
