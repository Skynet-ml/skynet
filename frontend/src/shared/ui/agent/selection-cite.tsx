"use client";

import * as React from "react";
import { createPortal } from "react-dom";

import { useCommandKey } from "@/shared/hooks/use-command-key";
import { msg } from "@/shared/lib/messages";
import { ChatsCircle, ChatText } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

import { rangeMarkdown } from "./selection-markdown";

const elementOf = (node: Node) => (node instanceof Element ? node : node.parentElement);

/** The selection as a range inside one agent text of `chat`, or null. */
export function citedRange(chat: Element, selection: Selection | null): Range | null {
  if (!selection?.rangeCount || selection.isCollapsed) return null;
  const range = selection.getRangeAt(0).cloneRange();
  const text = elementOf(range.startContainer)?.closest(".md-root");
  if (!text || text.classList.contains("md-user") || !chat.contains(text)) return null;
  if (!text.contains(range.endContainer)) {
    // A triple click on the last paragraph ends the selection at the start of what follows.
    const rest = range.cloneRange();
    rest.setStartAfter(text);
    if (rest.toString().trim()) return null;
    range.setEnd(text, text.childNodes.length);
  }
  return range.toString().trim() ? range : null;
}

/** Buttons over selected agent text: put it into the next message, or ask about it in a side chat. */
export function SelectionCite({
  marker,
  onCite,
  onAskSide,
}: {
  marker: React.RefObject<HTMLElement | null>;
  onCite: (markdown: string) => void;
  onAskSide?: (markdown: string) => void;
}) {
  const [cited, setCited] = React.useState<{ range: Range; x: number; y: number } | null>(null);
  // Half of the widest row of buttons, so it stays inside the window.
  const half = onAskSide ? 170 : 90;

  React.useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const hide = () => setCited(null);
    // The browser changes the selection after the event.
    const read = () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        const chat = marker.current?.parentElement;
        const range = chat ? citedRange(chat, window.getSelection()) : null;
        if (!range) return hide();
        const at = range.getBoundingClientRect();
        const above = at.top - 36;
        setCited({
          range,
          x: Math.min(Math.max(at.left + at.width / 2, half), window.innerWidth - half),
          y: above < 8 ? Math.min(at.bottom + 6, window.innerHeight - 40) : above,
        });
      });
    };
    const onChange = () => {
      if (window.getSelection()?.isCollapsed) hide();
    };
    document.addEventListener("pointerup", read);
    document.addEventListener("keyup", read);
    document.addEventListener("selectionchange", onChange);
    document.addEventListener("scroll", hide, true);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("pointerup", read);
      document.removeEventListener("keyup", read);
      document.removeEventListener("selectionchange", onChange);
      document.removeEventListener("scroll", hide, true);
    };
  }, [marker, half]);

  const take = (use: (markdown: string) => void) => () => {
    if (!cited) return false;
    use(rangeMarkdown(cited.range));
    window.getSelection()?.removeAllRanges();
    setCited(null);
  };
  useCommandKey("chat.citeSelection", take(onCite));

  if (!cited) return null;
  return createPortal(
    <div
      className="fixed z-50 flex w-max -translate-x-1/2 gap-1"
      style={{ left: cited.x, top: cited.y }}
      // A press must not take the selection away before the click.
      onMouseDown={(event) => event.preventDefault()}
    >
      <Button variant="outline" size="xs" className="shadow-sm" onClick={take(onCite)}>
        <ChatText aria-hidden="true" />
        {msg("shared.agent.cite_selection")}
      </Button>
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
