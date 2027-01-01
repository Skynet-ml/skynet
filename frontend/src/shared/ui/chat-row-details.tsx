import * as React from "react";

import type { ChatRowItem, ChatRowLayout } from "@/shared/lib/chat-row-layout";
import { cn } from "@/shared/lib/utils";
import { PushPin } from "@/shared/ui/icons";

/** What one chat has for each item: a text, or a mark with its own name. A chat without a value for an item leaves it out. */
export type ChatRowValues = Partial<Record<Exclude<ChatRowItem, "pin">, React.ReactNode>> & {
  pin?: boolean;
  /** The whole name of the project, for the pointer. */
  projectFull?: string;
};

/** The small facts of a chat row at one place: next to the title, or on the line below it. */
export function ChatRowDetails({
  layout,
  at,
  values,
}: {
  layout: ChatRowLayout;
  at: "beside" | "below";
  values: ChatRowValues;
}) {
  const parts = layout.flatMap(({ id, at: place }) => {
    if (place !== at) return [];
    if (id === "pin") {
      return values.pin
        ? [<PushPin key={id} className="size-2.5 shrink-0 text-muted-foreground/60" aria-hidden="true" />]
        : [];
    }
    const text = values[id];
    if (!text) return [];
    if (typeof text !== "string") return [<React.Fragment key={id}>{text}</React.Fragment>];
    return [
      <span
        key={id}
        className={cn(
          "min-w-0 truncate text-[0.75rem] text-muted-foreground",
          // A long name gives way; a time and a place are short and stay whole.
          id === "time" || id === "place" ? "shrink-0" : "shrink",
          at === "beside" && "max-w-[40%]",
        )}
        title={id === "project" ? values.projectFull : undefined}
        dir="auto"
      >
        {text}
      </span>,
    ];
  });
  if (parts.length === 0) return null;
  return at === "beside" ? <>{parts}</> : <span className="flex min-w-0 items-center gap-2">{parts}</span>;
}
