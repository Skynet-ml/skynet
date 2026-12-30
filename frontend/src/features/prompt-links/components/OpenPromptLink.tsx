"use client";

import * as React from "react";
import { takeKeptHash } from "@/shared/lib/kept-hash";

import { readPromptLink } from "../prompt-link";
import type { LinkedPrompt } from "../types";
import { PromptLinkDialog, PromptLinkErrorDialog } from "./PromptLinkDialog";

/** Reads the link in the address and shows its prompt before it becomes a draft. It never sends the prompt. */
export function OpenPromptLink({
  available,
  hasDraft,
  onUse,
  onLeave,
}: {
  /** Whether this app can open prompt links now. */
  available: () => Promise<boolean>;
  hasDraft: () => boolean;
  /** Make the prompt the draft of a new chat. */
  onUse: (prompt: LinkedPrompt) => void;
  onLeave: () => void;
}) {
  const [link, setLink] = React.useState<ReturnType<typeof readPromptLink> | null>(null);
  const readRef = React.useRef(false);
  React.useEffect(() => {
    if (readRef.current) return;
    readRef.current = true;
    const { pathname } = window.location;
    // A sign-in on the way here keeps the text in this tab.
    const kept = takeKeptHash();
    const hash = window.location.hash || kept;
    // The text leaves the address at once, so the history and a later redirect cannot carry it.
    window.history.replaceState(window.history.state, "", pathname);
    void available().then((ready) => (ready ? setLink(readPromptLink(hash)) : onLeave()));
  }, [available, onLeave]);

  if (!link) return null;
  if (!link.ok) return <PromptLinkErrorDialog error={link.error} onClose={onLeave} />;
  // The link's model stays out: nothing here can choose it for the new chat.
  const { text, hidden, repo } = link.prompt;
  const prompt = { text, hidden, repo };
  return (
    <PromptLinkDialog
      open
      prompt={prompt}
      hasDraft={hasDraft()}
      onOpenChange={onLeave}
      onUse={() => onUse(prompt)}
    />
  );
}
