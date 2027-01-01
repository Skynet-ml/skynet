// Which chat has a draft that came from a link. The session keeps it over the full page load of a link.
import type { PromptLinkContext } from "./types";

const KEY = "skynet:prompt-link-draft";
const MODEL_KEY = "skynet:prompt-link-model";
export const NEW_CHAT = "new";

type LinkedModel = Pick<PromptLinkContext, "cli" | "model">;

/** Without a chat, the draft is the one of the new chat. */
export function markLinkedDraft({ cli, model }: LinkedModel = {}, chat: string | null = null): void {
  try {
    sessionStorage.setItem(KEY, chat ?? NEW_CHAT);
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

/** The name of the chat whose draft came from a link, or null. */
export function linkedDraft(): string | null {
  try {
    return sessionStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function clearLinkedDraft(): void {
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    // Nothing is stored.
  }
}
