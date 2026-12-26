/**
 * The page content steps back a little while a modal dialog is open. The rule
 * `.page-step-back` in globals.css does the scaling.
 *
 * The window scrolls, so the page can be much taller than the screen, and a
 * scale around the middle of the page would move the part in view. This puts
 * the fixed point on the middle of the screen. Pass it as the ref of the
 * dialog overlay: it runs before the first frame of the open motion.
 */
export function anchorPageStepBack(overlay: HTMLElement | null): void {
  const page = overlay?.ownerDocument.querySelector<HTMLElement>(".page-step-back");
  if (!page?.offsetHeight) return;
  const { top, height } = page.getBoundingClientRect();
  // A second dialog measures a page that is already scaled; divide that out.
  const scale = height / page.offsetHeight;
  page.style.transformOrigin = `50% ${(window.innerHeight / 2 - top) / scale}px`;
}
