"use client";

import * as React from "react";
import { createPortal } from "react-dom";

import { msg } from "@/shared/lib/messages";
import { ChatText } from "@/shared/ui/icons";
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

/** A button over selected agent text that puts the text into the next message. */
export function SelectionCite({
  marker,
  onCite,
}: {
  marker: React.RefObject<HTMLElement | null>;
  onCite: (markdown: string) => void;
}) {
  const [cited, setCited] = React.useState<{ range: Range; x: number; y: number } | null>(null);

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
          x: Math.min(Math.max(at.left + at.width / 2, 90), window.innerWidth - 90),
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
  }, [marker]);

  if (!cited) return null;
  return createPortal(
    <Button
      variant="outline"
      size="xs"
      className="fixed z-50 -translate-x-1/2 shadow-sm"
      style={{ left: cited.x, top: cited.y }}
      // A press must not take the selection away before the click.
      onMouseDown={(event) => event.preventDefault()}
      onClick={() => {
        onCite(rangeMarkdown(cited.range));
        window.getSelection()?.removeAllRanges();
        setCited(null);
      }}
    >
      <ChatText aria-hidden="true" />
      {msg("shared.agent.cite_selection")}
    </Button>,
    document.body,
  );
}
