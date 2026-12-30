import { screenText } from "@/shared/lib/screen-texts";
import { ChatText, Wrench, type Icon } from "@/shared/ui/icons";
import type { HelpKind } from "./types";

export interface HelpEntry {
  kind: HelpKind;
  label: string;
  description: string;
  /** Other words that find it in the search. */
  keywords: string[];
  icon: Icon;
}

/** The two ways to get help, for the help menu and for the "Actions" group of the search. */
export function helpEntries(): HelpEntry[] {
  const text = screenText("ask_for_help");
  return (["agent", "feedback"] as const).map((kind) => ({
    kind,
    label: text(kind),
    description: text(`${kind}_hint`),
    keywords: text(`${kind}_keywords`).split(","),
    icon: kind === "agent" ? Wrench : ChatText,
  }));
}
