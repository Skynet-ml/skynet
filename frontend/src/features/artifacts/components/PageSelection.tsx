"use client";

import * as React from "react";
import { createPortal } from "react-dom";

import { msg } from "@/shared/lib/messages";
import { ChatsCircle, ChatText } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

export interface PageSelectionActions {
  /** Puts the text into the next message. */
  onCite?: (text: string) => void;
  /** Asks about the text in a side chat. */
  onAskSide?: (text: string) => void;
}

/** Buttons over text that the user selected in a page. The page cannot press them. */
export function PageSelection({
  ref,
  text,
  at,
  onCite,
  onAskSide,
  onClose,
}: PageSelectionActions & {
  ref: React.Ref<HTMLDivElement>;
  text: string;
  /** The selected text's place in the window. */
  at: { x: number; top: number; bottom: number };
  onClose: () => void;
}) {
  React.useEffect(() => {
    document.addEventListener("scroll", onClose, true);
    window.addEventListener("resize", onClose);
    return () => {
      document.removeEventListener("scroll", onClose, true);
      window.removeEventListener("resize", onClose);
    };
  }, [onClose]);
  // Half of the widest row of buttons, so it stays inside the window.
  const half = onCite && onAskSide ? 170 : 90;
  const above = at.top - 36;
  const take = (use: (text: string) => void) => () => {
    use(text);
    onClose();
  };
  return createPortal(
    <div
      ref={ref}
      // A dialog turns the pointer off for the rest of the page.
      className="pointer-events-auto fixed z-50 flex w-max -translate-x-1/2 gap-1"
      style={{
        left: Math.min(Math.max(at.x, half), window.innerWidth - half),
        top: above < 8 ? Math.min(at.bottom + 6, window.innerHeight - 40) : above,
      }}
      // A press must not take the selection away before the click.
      onMouseDown={(event) => event.preventDefault()}
    >
      {onCite && (
        <Button variant="outline" size="xs" className="shadow-sm" onClick={take(onCite)}>
          <ChatText aria-hidden="true" />
          {msg("shared.agent.cite_selection")}
        </Button>
      )}
      {onAskSide && (
        <Button variant="outline" size="xs" className="shadow-sm" onClick={take(onAskSide)}>
          <ChatsCircle aria-hidden="true" />
          {msg("side_chats.command")}
        </Button>
      )}
    </div>,
    document.body,
  );
}
