"use client";

import {
  LOCAL_OWNER,
  hasNewChatDraft,
  newChatHref,
  saveLinkedDraft,
} from "@/features/agent-panel";
import { engineReady } from "@/features/local-runtime";
import { markLinkedDraft, OpenPromptLink, type LinkedPrompt } from "@/features/prompt-links";
import { draftStorage } from "@/shared/lib/composer-draft-storage";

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

export default function NewPromptPage() {
  return <OpenPromptLink available={available} hasDraft={hasDraft} onUse={use} onLeave={leave} />;
}
