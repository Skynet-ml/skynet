// Whether the new chat's draft came from a link. The session keeps it over the full page load of a link.
import type { PromptLinkContext } from "./types";

const KEY = "skynet:prompt-link-draft";
const MODEL_KEY = "skynet:prompt-link-model";

type LinkedModel = Pick<PromptLinkContext, "cli" | "model">;

export function markLinkedDraft({ cli, model }: LinkedModel = {}): void {
  try {
    sessionStorage.setItem(KEY, "1");
    if (cli || model) sessionStorage.setItem(MODEL_KEY, JSON.stringify({ cli, model }));
    else sessionStorage.removeItem(MODEL_KEY);
  } catch {
    // Without storage the note does not show; the dialog already gave the warning.
  }
}

/** The model that the link names, for one new chat: the next call gives null. */
export function takeLinkedModel(): LinkedModel | null {
  try {
    const kept = sessionStorage.getItem(MODEL_KEY);
    sessionStorage.removeItem(MODEL_KEY);
    return kept ? (JSON.parse(kept) as LinkedModel) : null;
  } catch {
    return null;
  }
}

export function isLinkedDraft(): boolean {
  try {
    return sessionStorage.getItem(KEY) !== null;
  } catch {
    return false;
  }
}

export function clearLinkedDraft(): void {
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    // Nothing is stored.
  }
}
