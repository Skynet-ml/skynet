const FOCUSABLE =
  'button:not(:disabled), a[href], input:not(:disabled), textarea:not(:disabled), select:not(:disabled), [contenteditable="true"], [tabindex]:not([tabindex="-1"])';
// Where the user goes on: the text field of the area, else its current item.
const FIRST_TARGETS = ['textarea:not(:disabled), [contenteditable="true"]', "[aria-current]"];

const lastFocused = new WeakMap<Element, HTMLElement>();

const visible = (el: Element) =>
  el.isConnected &&
  !el.closest('[hidden], [inert], [aria-hidden="true"]') &&
  getComputedStyle(el).visibility !== "hidden" &&
  [...el.getClientRects()].some((rect) => rect.width > 0 && rect.height > 0);

/** What an element needs to be a stop of F6, in the order of the round. */
export const WORKSPACE_AREAS = {
  sidebar: { "data-workspace-area": 10 },
  page: { "data-workspace-area": 20 },
  chat: { "data-workspace-area": 30 },
  pane: { "data-workspace-area": 40 },
} as const;

/** The areas on screen, in order. The page counts only while no chat or pane is inside it. */
function areas(): HTMLElement[] {
  const all = [...document.querySelectorAll<HTMLElement>("[data-workspace-area]")].filter(visible);
  return all
    .filter((area) => !all.some((other) => other !== area && area.contains(other)))
    .sort((a, b) => Number(a.dataset.workspaceArea) - Number(b.dataset.workspaceArea));
}

function targetOf(area: HTMLElement): HTMLElement {
  const last = lastFocused.get(area);
  if (last && area.contains(last) && visible(last)) return last;
  for (const selector of [...FIRST_TARGETS, FOCUSABLE]) {
    const found = [...area.querySelectorAll<HTMLElement>(selector)].find(
      (el) => el.matches(FOCUSABLE) && visible(el),
    );
    if (found) return found;
  }
  // Only now, so that a click on an empty place in an area does not focus the area.
  area.tabIndex = -1;
  return area;
}

/**
 * Move the keyboard focus to the next area, or to the one before, and round at the end.
 * An area gets the focus back on the control that had it last. It only moves the focus: it
 * opens no pane and no tab. An open dialog keeps the focus.
 */
export function moveAreaFocus(direction: 1 | -1): void {
  if (document.querySelector('[role$="dialog"][data-state="open"]')) return;
  const stops = areas();
  if (stops.length === 0) return;
  const active = document.activeElement;
  const at = stops.findIndex((area) => area.contains(active));
  if (at >= 0 && active instanceof HTMLElement) lastFocused.set(stops[at]!, active);
  const next =
    at < 0 ? (direction > 0 ? 0 : stops.length - 1) : (at + direction + stops.length) % stops.length;
  targetOf(stops[next]!).focus({ preventScroll: true });
}
