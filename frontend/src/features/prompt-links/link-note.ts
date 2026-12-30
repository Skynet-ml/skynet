// Whether the new chat's draft came from a link. The session keeps it over the full page load of a link.
const KEY = "skynet:prompt-link-draft";

export function markLinkedDraft(): void {
  try {
    sessionStorage.setItem(KEY, "1");
  } catch {
    // Without storage the note does not show; the dialog already gave the warning.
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
