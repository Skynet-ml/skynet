/**
 * The hash of a prompt link while its reader signs in.
 *
 * It holds the text of a prompt, so it stays in this tab and never goes into an address that a server reads.
 */
const KEY = "skynet.prompt-link.hash";

export function keepHash(hash: string): void {
  try {
    window.sessionStorage.setItem(KEY, hash);
  } catch {
    // Without storage the link opens an empty chat after the sign-in; a server still never sees the text.
  }
}

/** Gives the kept hash once, and forgets it. */
export function takeKeptHash(): string {
  try {
    const hash = window.sessionStorage.getItem(KEY) ?? "";
    window.sessionStorage.removeItem(KEY);
    return hash;
  } catch {
    return "";
  }
}
