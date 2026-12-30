"use client";

import * as React from "react";
import { Popover as PopoverPrimitive } from "radix-ui";

import { isMac } from "@/shared/hooks/use-is-mac";
import { chosenFirst, useEditors } from "@/shared/lib/desktop-editors";
import { msg } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { COMPACT_POPOVER_ITEM_CLASS } from "@/shared/ui/compact-popover-menu";
import { AppWindow, CaretRight, Code, FolderOpen } from "@/shared/ui/icons";
import {
  ContextMenuItem,
  ContextMenuSub,
  ContextMenuSubContent,
  ContextMenuSubTrigger,
} from "@/shared/ui/primitives/context-menu";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";

const ICON = "size-4 shrink-0 text-muted-foreground";

interface RowProps {
  className?: string;
  disabled?: boolean;
  onSelect?: () => void;
  children: React.ReactNode;
}

/** The parts of one kind of menu. A row of one kind does not work inside another kind. */
interface MenuParts {
  Item: React.ComponentType<RowProps>;
  Sub: React.ComponentType<{ children: React.ReactNode }>;
  SubTrigger: React.ComponentType<Omit<RowProps, "onSelect">>;
  SubContent: React.ComponentType<{ children: React.ReactNode }>;
  /** A row inside the second menu. */
  SubItem: React.ComponentType<RowProps>;
}

const PARTS = {
  dropdown: {
    Item: DropdownMenuItem,
    Sub: DropdownMenuSub,
    SubTrigger: DropdownMenuSubTrigger,
    SubContent: DropdownMenuSubContent,
    SubItem: DropdownMenuItem,
  },
  context: {
    Item: ContextMenuItem,
    Sub: ContextMenuSub,
    SubTrigger: ContextMenuSubTrigger,
    SubContent: ContextMenuSubContent,
    SubItem: ContextMenuItem,
  },
  // The compact menu is a popover with buttons, so its second menu is a dropdown of its own.
  popover: {
    Item: ({ onSelect, children, ...props }) => (
      <PopoverPrimitive.Close asChild>
        <button
          type="button"
          onClick={onSelect}
          {...props}
          className={cn(COMPACT_POPOVER_ITEM_CLASS, "disabled:pointer-events-none disabled:opacity-50")}
        >
          {children}
        </button>
      </PopoverPrimitive.Close>
    ),
    Sub: ({ children }) => (
      <DropdownMenu modal={false} dir={getActiveDir()}>
        {children}
      </DropdownMenu>
    ),
    SubTrigger: ({ children }) => (
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          className={cn(COMPACT_POPOVER_ITEM_CLASS, "data-[state=open]:bg-muted")}
        >
          {children}
          <CaretRight
            className="ms-auto size-3.5 shrink-0 text-muted-foreground rtl:-scale-x-100"
            aria-hidden="true"
          />
        </button>
      </DropdownMenuTrigger>
    ),
    SubContent: ({ children }) => (
      <DropdownMenuContent
        side={getActiveDir() === "rtl" ? "left" : "right"}
        align="start"
        className="min-w-44"
      >
        {children}
      </DropdownMenuContent>
    ),
    SubItem: DropdownMenuItem,
  },
} satisfies Record<string, MenuParts>;

/**
 * The rows of a file, diff or chat menu that open its place on this computer.
 *
 * Args:
 *   menu: The kind of menu that holds the rows.
 *   onOpen: Opens the place in an editor, which becomes the last choice; null uses the last choice.
 *   onShowInFiles: Shows the place in the file manager. Without it, that row does not show.
 */
export function OpenInEditorItems({
  menu,
  itemClassName,
  disabled,
  onOpen,
  onShowInFiles,
}: {
  menu: keyof typeof PARTS;
  itemClassName?: string;
  disabled?: boolean;
  onOpen?: (editorId: string | null) => void;
  onShowInFiles?: () => void;
}) {
  const { list } = useEditors();
  const { Item, Sub, SubTrigger, SubContent, SubItem }: MenuParts = PARTS[menu];
  const [first, ...others] = list ? chosenFirst(list) : [];
  const row = { className: itemClassName, disabled };
  return (
    <>
      {onOpen && (
        <Item
          {...row}
          disabled={disabled || (list !== null && !first)}
          onSelect={() => onOpen(first?.id ?? null)}
        >
          <Code className={ICON} aria-hidden="true" />
          {first
            ? msg("open_in_editor.open_in", { name: first.label })
            : // Until the list arrives, the desktop app picks the editor.
              msg(list ? "open_in_editor.none" : "shared.file.open_editor")}
        </Item>
      )}
      {onOpen && !disabled && others.length > 0 && (
        <Sub>
          <SubTrigger {...row}>
            <AppWindow className={ICON} aria-hidden="true" />
            {msg("open_in_editor.other")}
          </SubTrigger>
          <SubContent>
            {others.map(({ id, label }) => (
              <SubItem key={id} className={itemClassName} onSelect={() => onOpen(id)}>
                <bdi>{label}</bdi>
              </SubItem>
            ))}
          </SubContent>
        </Sub>
      )}
      {onShowInFiles && (
        <Item {...row} onSelect={onShowInFiles}>
          <FolderOpen className={ICON} aria-hidden="true" />
          {isMac()
            ? msg("open_in_editor.show_in", { name: "Finder" })
            : msg("sidebar.chats.show_in_folder")}
        </Item>
      )}
    </>
  );
}
