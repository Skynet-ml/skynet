import { msg } from "@/shared/lib/messages";

/** The word for one, or for the number. */
export const counted = (name: "messages" | "files" | "commits", count: number) =>
  msg(`machine_handoff.${name}_${count === 1 ? "one" : "many"}`, { count });
