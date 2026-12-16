// 5.5rem: how far globals.css lifts a corner toast above a marked footer.
const CLEARANCE_PX = 88;

/**
 * Mark a footer with `data-toast-clearance` while it sits where a corner toast would cover it.
 *
 * The IntersectionObserver catches a footer that moves without resizing (a sibling
 * mounts). The ResizeObserver catches `display: none` on a footer that already sat
 * outside the shrunk root, which sends no intersection entry.
 *
 * Args:
 *   footer: The footer element to watch and mark.
 *
 * Returns:
 *   A cleanup that stops watching and unmarks the footer, so a hidden tab lifts nothing.
 */
export function watchToastClearance(footer: Element): () => void {
  const measure = () => {
    const rect = footer.getBoundingClientRect();
    footer.toggleAttribute("data-toast-clearance", rect.height > 0 && rect.bottom > window.innerHeight - CLEARANCE_PX);
  };
  const position = new IntersectionObserver(measure, {
    rootMargin: `0px 0px -${CLEARANCE_PX}px 0px`,
    threshold: [0, 1],
  });
  const size = new ResizeObserver(measure);
  position.observe(footer);
  size.observe(footer);
  return () => {
    position.disconnect();
    size.disconnect();
    footer.removeAttribute("data-toast-clearance");
  };
}
