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
  inApp = false,
  onUse,
  onLeave,
}: {
  /** Whether this app can open prompt links now. */
  available: () => Promise<boolean>;
  hasDraft: () => boolean;
  /** This page is the hosted site: the prompt goes to the desktop app, which asks again. */
  inApp?: boolean;
  /** Make the prompt the draft of a new chat, or open the desktop app with it. */
  onUse: (prompt: LinkedPrompt) => void;
  onLeave: () => void;
}) {
  const [link, setLink] = React.useState<ReturnType<typeof readPromptLink> | null>(null);
  // How many links this page read. Only the answer for the newest one counts.
  const readRef = React.useRef(0);
  React.useEffect(() => {
    const read = (hash: string) => {
      const turn = ++readRef.current;
      // The text leaves the address at once, so the history and a later redirect cannot carry it.
      window.history.replaceState(window.history.state, "", window.location.pathname);
      void available().then((ready) => {
        if (turn !== readRef.current) return;
        if (ready) setLink(readPromptLink(hash));
        else onLeave();
      });
    };
    if (readRef.current === 0) {
      // A sign-in on the way here keeps the text in this tab.
      const kept = takeKeptHash();
      read(window.location.hash || kept);
    }
    // The desktop app opens a link from outside on a page that is already here: only the hash changes.
    const changed = () => {
      if (window.location.hash) read(window.location.hash);
    };
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  }, [available, onLeave]);

  if (!link) return null;
  if (!link.ok) return <PromptLinkErrorDialog error={link.error} onClose={onLeave} />;
  const { prompt } = link;
  return (
    <PromptLinkDialog
      open
      prompt={prompt}
      hasDraft={hasDraft()}
      inApp={inApp}
      onOpenChange={onLeave}
      onUse={() => onUse(prompt)}
    />
  );
}
