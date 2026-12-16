// 5.5rem: how far globals.css lifts a corner toast above a marked footer.
const CLEARANCE_PX = 88;

/**
 * Mark a footer with `data-toast-clearance` while it sits where a corner toast would cover it.
 *
 * An IntersectionObserver, because the footer also moves when a sibling mounts
 * without any element changing size.
 *
 * Args:
 *   footer: The footer element to watch and mark.
 *
 * Returns:
 *   A cleanup that stops watching and unmarks the footer, so a hidden tab lifts nothing.
 */
export function watchToastClearance(footer: Element): () => void {
  const observer = new IntersectionObserver(
    (entries) => {
      const entry = entries.at(-1);
      if (!entry) return;
      const rect = entry.boundingClientRect;
      const limit = entry.rootBounds?.bottom ?? window.innerHeight - CLEARANCE_PX;
      footer.toggleAttribute("data-toast-clearance", rect.height > 0 && rect.bottom > limit);
    },
    { rootMargin: `0px 0px -${CLEARANCE_PX}px 0px`, threshold: [0, 1] },
  );
  observer.observe(footer);
  return () => {
    observer.disconnect();
    footer.removeAttribute("data-toast-clearance");
  };
}
