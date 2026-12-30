import { screenText } from "@/shared/lib/screen-texts";

export const text = screenText("machine_handoff");

/** The word for one, or for the number. */
export const counted = (name: string, count: number) =>
  text(`${name}_${count === 1 ? "one" : "many"}`, { count });
