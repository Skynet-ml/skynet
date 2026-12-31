"use client";

import { useEngineReady } from "@/features/local-runtime";
import { copyPromptLink, linkContext, linkOrigin, type LinkDraft } from "../copy-link";
import { CopyPromptLinkItems } from "./CopyPromptLinkItems";

/** The copy rows of the composer's add menu, for the draft now; nothing while the engine is off. */
export function CopyPromptLink({ prompt, repo, model }: LinkDraft) {
  if (!useEngineReady()) return null;
  return (
    <CopyPromptLinkItems
      origin={linkOrigin()}
      prompt={prompt}
      context={linkContext({ repo, model })}
      onCopy={copyPromptLink}
    />
  );
}
