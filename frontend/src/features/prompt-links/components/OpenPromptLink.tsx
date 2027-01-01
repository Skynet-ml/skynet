"use client";

import * as React from "react";
import { takeKeptHash } from "@/shared/lib/kept-hash";
import { LoadingState } from "@/shared/ui/loading-state";

import { readPromptLink } from "../prompt-link";
import { opensApp } from "../remember-app";
import type { LinkedPrompt, LinkTarget, PromptLinkError } from "../types";
import { PromptLinkDialog, PromptLinkErrorDialog } from "./PromptLinkDialog";

type Opened = { prompt: LinkedPrompt; target: LinkTarget } | { error: PromptLinkError };

const inNewChat = async ({ text }: LinkedPrompt): Promise<LinkTarget> => ({ kind: "new", text });

/** Reads the link in the address and shows its prompt before it becomes a draft. It never sends the prompt. */
export function OpenPromptLink({
  available,
  find = inNewChat,
  hasDraft,
  inApp = false,
  onUse,
  onLeave,
}: {
  /** Whether this app can open prompt links now. */
  available: () => Promise<boolean>;
  /** What the link opens, or why nothing can open. It must only read. */
  find?: (prompt: LinkedPrompt) => Promise<LinkTarget | PromptLinkError>;
  hasDraft: (target: LinkTarget) => boolean;
  /** This page is the hosted site: the prompt goes to the desktop app, which asks again. */
  inApp?: boolean;
  /** Make the prompt the draft of a chat, or open the desktop app with it. */
  onUse: (prompt: LinkedPrompt, target: LinkTarget) => unknown;
  onLeave: () => void;
}) {
  const [link, setLink] = React.useState<Opened | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [opened, setOpened] = React.useState(false);
  // How many links this page read. Only the answer for the newest one counts.
  const readRef = React.useRef(0);
  const reopen = React.useEffectEvent((prompt: LinkedPrompt, target: LinkTarget) => {
    // A text with hidden characters can hide its purpose, so the user reads that one first.
    if (inApp && prompt.hidden === 0 && opensApp()) onUse(prompt, target);
  });
  React.useEffect(() => {
    const read = (hash: string) => {
      const turn = ++readRef.current;
      // The text leaves the address at once, so the history and a later redirect cannot carry it.
      window.history.replaceState(window.history.state, "", window.location.pathname);
      void available().then(async (ready) => {
        if (turn !== readRef.current) return;
        if (!ready) return onLeave();
        const link = readPromptLink(hash);
        const target = link.ok ? await find(link.prompt) : link.error;
        if (turn !== readRef.current) return;
        if (!link.ok || typeof target === "string") return setLink({ error: target as PromptLinkError });
        setLink({ prompt: link.prompt, target });
        reopen(link.prompt, target);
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
  }, [available, find, onLeave]);

  if (!link) return <LoadingState name="prompt-link" fullPage />;
  if ("error" in link) return <PromptLinkErrorDialog error={link.error} onClose={onLeave} />;
  const { prompt, target } = link;
  const draft = hasDraft(target);
  return (
    <PromptLinkDialog
      open
      prompt={prompt}
      target={target}
      hasDraft={draft}
      busy={busy}
      opened={opened}
      inApp={inApp}
      onOpenChange={onLeave}
      onUse={async () => {
        // Another tab can save a draft while this dialog is open. The user must see the warning first.
        if (!draft && hasDraft(target)) return setLink({ prompt, target });
        setBusy(true);
        try {
          await onUse(prompt, target);
          setOpened(true);
        } finally {
          setBusy(false);
        }
      }}
    />
  );
}
