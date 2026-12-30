"use client";

import { msg } from "@/shared/lib/messages";
import { AppWindow, Code, FolderOpen } from "@/shared/ui/icons";
import {
  DropdownMenuItem,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { chosenFirst } from "../chosen-first";
import type { OpenInEditorProps } from "../types";

const ICON = "size-4 shrink-0 text-muted-foreground";

/** The rows of a file, diff or chat menu that open its place on this computer. */
export function OpenInEditorItems({ list, fileManager, onOpen, onShowInFiles }: OpenInEditorProps) {
  const [first, ...others] = chosenFirst(list);
  return (
    <>
      {first ? (
        <DropdownMenuItem onSelect={() => onOpen(first.id)}>
          <Code className={ICON} aria-hidden="true" />
          {msg("open_in_editor.open_in", { name: first.label })}
        </DropdownMenuItem>
      ) : (
        <DropdownMenuItem disabled>
          <Code className={ICON} aria-hidden="true" />
          {msg("open_in_editor.none")}
        </DropdownMenuItem>
      )}
      {others.length > 0 && (
        <DropdownMenuSub>
          <DropdownMenuSubTrigger>
            <AppWindow className={ICON} aria-hidden="true" />
            {msg("open_in_editor.other")}
          </DropdownMenuSubTrigger>
          <DropdownMenuSubContent>
            {others.map(({ id, label }) => (
              <DropdownMenuItem key={id} onSelect={() => onOpen(id)}>
                <bdi>{label}</bdi>
              </DropdownMenuItem>
            ))}
          </DropdownMenuSubContent>
        </DropdownMenuSub>
      )}
      <DropdownMenuItem onSelect={onShowInFiles}>
        <FolderOpen className={ICON} aria-hidden="true" />
        {msg("open_in_editor.show_in", { name: fileManager })}
      </DropdownMenuItem>
    </>
  );
}
