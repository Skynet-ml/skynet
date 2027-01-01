"use client";

import * as React from "react";
import { clearLinkedDraft, linkedDraft, NEW_CHAT } from "../link-note";
import { PromptLinkNote } from "./PromptLinkNote";

/** The note above a draft that a link wrote, until the user sends, empties or closes it. */
export function LinkedDraftNote({
  chat,
  draft,
  className,
}: {
  /** The open chat; null for the new chat. */
  chat: string | null;
  draft: string;
  className?: string;
}) {
  const [mark, setMark] = React.useState<string | null>(null);
  React.useEffect(() => setMark(linkedDraft()), []);
  const linked = mark === (chat ?? NEW_CHAT);
  const filled = draft.trim() !== "";
  // The saved draft loads after the first draw, so only a draft that was there can be gone.
  const seen = React.useRef(false);
  const dismiss = () => {
    clearLinkedDraft();
    setMark(null);
  };
  React.useEffect(() => {
    if (!linked) return;
    if (filled) seen.current = true;
    else if (seen.current) dismiss();
  }, [linked, filled]);
  if (!linked || !filled) return null;
  return (
    <div className={className}>
      <PromptLinkNote onDismiss={dismiss} />
    </div>
  );
}
