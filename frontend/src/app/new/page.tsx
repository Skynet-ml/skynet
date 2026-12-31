"use client";

import {
  LOCAL_OWNER,
  hasNewChatDraft,
  newChatHref,
  saveLinkedDraft,
} from "@/features/agent-panel";
import { engineReady } from "@/features/local-runtime";
import { makeAppLink, markLinkedDraft, OpenPromptLink, type LinkedPrompt } from "@/features/prompt-links";
import { draftStorage } from "@/shared/lib/composer-draft-storage";
import { isLocalMode } from "@/shared/lib/runtime-env";

// A full load, because the open panel does not read a draft that another page saved.
const leave = () => window.location.replace("/chat");

const available = async () => draftStorage() !== null && (await engineReady());

const hasDraft = () => hasNewChatDraft(LOCAL_OWNER, draftStorage()!);

function use({ text, repo, cli, model }: LinkedPrompt) {
  saveLinkedDraft(LOCAL_OWNER, text, draftStorage()!);
  markLinkedDraft({ cli, model });
  window.location.replace(
    newChatHref(repo ? { provider: "github", repository: repo, path: null } : null),
  );
}

// The hosted site has no local engine. The page stays: nothing tells it whether the app opened.
const always = async () => true;
const noDraft = () => false;
const openApp = (prompt: LinkedPrompt) =>
  window.location.assign(makeAppLink(window.location.hostname, prompt));
const home = () => window.location.replace("/");

export default function NewPromptPage() {
  if (!isLocalMode())
    return <OpenPromptLink inApp available={always} hasDraft={noDraft} onUse={openApp} onLeave={home} />;
  return <OpenPromptLink available={available} hasDraft={hasDraft} onUse={use} onLeave={leave} />;
}
