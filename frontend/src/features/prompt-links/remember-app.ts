// The choice on the hosted site to open the desktop app for each link. It stays in this browser.
const KEY = "skynet:prompt-link-app";

export function opensApp(): boolean {
  try {
    return localStorage.getItem(KEY) !== null;
  } catch {
    return false;
  }
}

export function rememberApp(on: boolean): void {
  try {
    if (on) localStorage.setItem(KEY, "1");
    else localStorage.removeItem(KEY);
  } catch {
    // Without storage the page asks each time, and its box stays empty.
  }
}
