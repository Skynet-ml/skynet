"use client";

import * as React from "react";
import { clearLinkedDraft, isLinkedDraft } from "../link-note";
import { PromptLinkNote } from "./PromptLinkNote";

/** The note above a new chat's draft that a link wrote, until the user sends, empties or closes it. */
export function LinkedDraftNote({
  newChat,
  draft,
  className,
}: {
  /** The composer is on the new chat, which holds the draft of a link. */
  newChat: boolean;
  draft: string;
  className?: string;
}) {
  const [linked, setLinked] = React.useState(false);
  React.useEffect(() => setLinked(isLinkedDraft()), []);
  const filled = draft.trim() !== "";
  // The saved draft loads after the first draw, so only a draft that was there can be gone.
  const seen = React.useRef(false);
  const dismiss = () => {
    clearLinkedDraft();
    setLinked(false);
  };
  React.useEffect(() => {
    if (!linked || !newChat) return;
    if (filled) seen.current = true;
    else if (seen.current) dismiss();
  }, [linked, newChat, filled]);
  if (!linked || !newChat || !filled) return null;
  return (
    <div className={className}>
      <PromptLinkNote onDismiss={dismiss} />
    </div>
  );
}
