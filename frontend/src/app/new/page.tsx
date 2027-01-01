"use client";

import { engineReady } from "@/features/local-runtime";
import { makeAppLink, OpenPromptLink, type LinkedPrompt } from "@/features/prompt-links";
import { draftStorage } from "@/shared/lib/composer-draft-storage";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { findTarget, losesDraft, openTarget } from "./open-link";

// A full load, because the open panel does not read a draft that another page saved.
const leave = () => window.location.replace("/chat");

const available = async () => draftStorage() !== null && (await engineReady());

// The hosted site has no local engine. The page stays: nothing tells it whether the app opened.
const always = async () => true;
const noDraft = () => false;
const openApp = (prompt: LinkedPrompt) =>
  window.location.assign(makeAppLink(window.location.hostname, prompt));
const home = () => window.location.replace("/");

export default function NewPromptPage() {
  if (!isLocalMode())
    return <OpenPromptLink inApp available={always} hasDraft={noDraft} onUse={openApp} onLeave={home} />;
  return (
    <OpenPromptLink
      available={available}
      find={findTarget}
      hasDraft={losesDraft}
      onUse={openTarget}
      onLeave={leave}
    />
  );
}
