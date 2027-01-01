import { toast } from "react-toastify";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { hostedAppUrl } from "@/shared/lib/share-link";
import { linkModelNames } from "./linked-model";
import { makePromptLink } from "./prompt-link";
import type { PromptLinkContext } from "./types";

/** The composer's draft, with the repository (`owner/name` on GitHub) and the model id of its chat. */
export interface LinkDraft {
  prompt: string;
  repo?: string | null;
  model?: string | null;
}

export function linkContext({ repo, model }: Omit<LinkDraft, "prompt">): PromptLinkContext {
  return { repo: repo ?? undefined, ...linkModelNames(model) };
}

/**
 * The site of a copied link. The address of the desktop app works on this computer only and changes with
 * each start, so its links go to the hosted site, whose page opens the app of the person who reads them.
 */
export function linkOrigin(): string {
  const site = isLocalMode() ? hostedAppUrl("/") : null;
  return site ? new URL(site).origin : window.location.origin;
}

export function copyPromptLink(link: string): void {
  void navigator.clipboard.writeText(link).then(
    () => toast.success(msg("share.link_copied")),
    () => toast.error(msg("clipboard.copy_failed")),
  );
}

// The app search reads the draft when it opens, so typing does not draw the search again.
let shown: LinkDraft | null = null;

/** Tell the app search which draft the composer shows. Null when no composer shows. */
export function showLinkDraft(draft: LinkDraft | null): void {
  shown = draft;
}

/** The links for the draft on screen; null when there is no text or it is too long. */
export function draftLinks(): { plain: string; full: string } | null {
  if (!shown) return null;
  const origin = linkOrigin();
  const plain = makePromptLink(origin, shown.prompt);
  const full = makePromptLink(origin, shown.prompt, linkContext(shown));
  return plain && full ? { plain, full } : null;
}
