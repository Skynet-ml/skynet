import { useState } from "react";

const SLIDE =
  "animate-in fade-in-0 duration-(--duration-dialog-in) ease-(--ease-snappy) motion-reduce:animate-none";
const FORWARD = `${SLIDE} slide-in-from-right-4 rtl:slide-in-from-left-4`;
const BACK = `${SLIDE} slide-in-from-left-4 rtl:slide-in-from-right-4`;

/**
 * The entrance of a step that takes the place of another one: a later step comes
 * from the side the reader moves to, an earlier step from the other side.
 *
 * Args:
 *   index: The place of the step on view. Give the element of each step its own React key.
 *   shown: False while the dialog of the steps is closed; its first step then has no slide.
 *
 * Returns:
 *   The class of the element, or nothing before the first move.
 */
export function useStepSlide(index: number, shown = true): string | undefined {
  const [last, setLast] = useState(index);
  const [slide, setSlide] = useState<string>();
  if (last !== index) {
    setLast(index);
    setSlide(index > last ? FORWARD : BACK);
  } else if (!shown && slide) setSlide(undefined);
  return slide;
}
