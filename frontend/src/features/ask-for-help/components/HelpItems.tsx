"use client";

import { DropdownMenuItem } from "@/shared/ui/primitives/dropdown-menu";
import { helpEntries } from "../help-entries";
import type { HelpKind } from "../types";

/** The rows of the help menu. */
export function HelpItems({ onOpen }: { onOpen: (kind: HelpKind) => void }) {
  return helpEntries().map(({ kind, label, icon: Icon }) => (
    <DropdownMenuItem key={kind} onSelect={() => onOpen(kind)}>
      <Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      {label}
    </DropdownMenuItem>
  ));
}
