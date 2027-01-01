"use client";

import type { ReactNode } from "react";
import { Popover as PopoverPrimitive } from "radix-ui";
import { QuitNoticeHost } from "@/features/desktop-behaviour";
import { msg } from "@/shared/lib/messages";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
} from "@/shared/ui/compact-popover-menu";
import { AppWindow, ArrowUUpLeft } from "@/shared/ui/icons";
import { EmptyState } from "@/shared/ui/empty-state";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import type { PopOutActions } from "../types";

/** The row of a chat menu that moves the chat to its own window. */
export function PopOutItem({ onPopOut }: { onPopOut: () => void }) {
  return (
    <PopoverPrimitive.Close asChild>
      <button type="button" onClick={onPopOut} className={COMPACT_POPOVER_ITEM_CLASS}>
        <AppWindow className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
        <span className="flex-1 text-start">{msg("pop_out.open")}</span>
      </button>
    </PopoverPrimitive.Close>
  );
}

/** The whole small window: the chat's name, the way back, and the chat itself. */
export function PopOutWindow({
  title,
  onReturn,
  children,
}: {
  title: string;
  onReturn: PopOutActions["onReturn"];
  children: ReactNode;
}) {
  const back = msg("pop_out.return");
  return (
    <div className="flex h-full min-w-0 flex-col bg-background">
      {/* `app-shell-header` keeps room for the window buttons and moves the window. */}
      <header className="app-shell-header flex h-11 shrink-0 items-center gap-2 border-b border-border/40 ps-4 pe-2">
        <h1 dir="auto" className="min-w-0 flex-1 truncate text-start text-sm! font-medium!">
          {title}
        </h1>
        <TooltipButton tooltip={back}>
          <Button type="button" variant="ghost" size="icon-sm" aria-label={back} onClick={onReturn}>
            <ArrowUUpLeft className="size-4 rtl:-scale-x-100" aria-hidden="true" />
          </Button>
        </TooltipButton>
      </header>
      <div className="flex min-h-0 flex-1 flex-col">{children}</div>
      <QuitNoticeHost />
    </div>
  );
}

/** What the main window shows in place of a chat that is in its own window. */
export function PoppedOutNotice({ onReturn, onShow }: PopOutActions) {
  return (
    <EmptyState
      className="m-auto"
      icon={AppWindow}
      title={msg("pop_out.away_title")}
      description={msg("pop_out.away_body")}
    >
      <div className="flex flex-wrap justify-center gap-2">
        <Button type="button" onClick={onReturn}>
          {msg("pop_out.return_here")}
        </Button>
        <Button type="button" variant="ghost" onClick={onShow}>
          {msg("pop_out.show")}
        </Button>
      </div>
    </EmptyState>
  );
}
