"use client";

import type { ReactNode } from "react";
import { screenText } from "@/shared/lib/screen-texts";
import { AppWindow, ArrowUUpLeft } from "@/shared/ui/icons";
import { EmptyState } from "@/shared/ui/empty-state";
import { Button } from "@/shared/ui/primitives/button";
import { DropdownMenuItem } from "@/shared/ui/primitives/dropdown-menu";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import type { PopOutActions } from "../types";

/** The row of a chat menu that moves the chat to its own window. */
export function PopOutItem({ onPopOut }: { onPopOut: () => void }) {
  return (
    <DropdownMenuItem onSelect={onPopOut}>
      <AppWindow className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      {screenText("pop_out")("open")}
    </DropdownMenuItem>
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
  const back = screenText("pop_out")("return");
  return (
    <div className="flex h-full min-w-0 flex-col bg-background">
      <header className="flex h-11 shrink-0 items-center gap-2 border-b border-border/40 ps-4 pe-2">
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
    </div>
  );
}

/** What the main window shows in place of a chat that is in its own window. */
export function PoppedOutNotice({ onReturn, onShow }: PopOutActions) {
  const text = screenText("pop_out");
  return (
    <EmptyState
      className="m-auto"
      icon={AppWindow}
      title={text("away_title")}
      description={text("away_body")}
    >
      <div className="flex flex-wrap justify-center gap-2">
        <Button type="button" onClick={onReturn}>
          {text("return_here")}
        </Button>
        <Button type="button" variant="ghost" onClick={onShow}>
          {text("show")}
        </Button>
      </div>
    </EmptyState>
  );
}
