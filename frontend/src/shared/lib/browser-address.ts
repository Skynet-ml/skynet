/**
 * What the address bar of the built-in browser does with typed text: open it as
 * an address, or search for it. The rules are those of the engine's own browser.
 */

export const SEARCH_ENGINES = {
  duckduckgo: { name: "DuckDuckGo", template: "https://duckduckgo.com/?q=%s" },
  google: { name: "Google", template: "https://www.google.com/search?q=%s" },
  bing: { name: "Bing", template: "https://www.bing.com/search?q=%s" },
  brave: { name: "Brave Search", template: "https://search.brave.com/search?q=%s" },
  kagi: { name: "Kagi", template: "https://kagi.com/search?q=%s" },
  ecosia: { name: "Ecosia", template: "https://www.ecosia.org/search?q=%s" },
} as const;

export type SearchEngine = keyof typeof SEARCH_ENGINES | "custom";

const TEMPLATE_MAX = 2048;

const fill = (template: string, query: string) =>
  template.replaceAll("%s", () => encodeURIComponent(query));

/**
 * Check the address of the user's own search engine.
 *
 * Args:
 *   template: The address, with `%s` where the search words go.
 *
 * Returns:
 *   True for a web address whose site stays the same for each search.
 */
export function isSearchTemplate(template: string): boolean {
  if (!template.includes("%s") || template.length > TEMPLATE_MAX) return false;
  // Words in the host would let the typed text choose the site.
  const site = (query: string) => {
    const url = new URL(fill(template, query));
    if (url.protocol !== "https:" && url.protocol !== "http:") throw new Error("not a web page");
    return `${url.username}:${url.password}@${url.host}`;
  };
  try {
    return site("a") === site("b");
  } catch {
    return false;
  }
}

/** The address that searches for the words. An invalid own engine falls back to the default one. */
export function searchUrl(engine: SearchEngine, customUrl: string, query: string): string {
  const own = engine === "custom" ? customUrl : SEARCH_ENGINES[engine].template;
  return fill(isSearchTemplate(own) ? own : SEARCH_ENGINES.duckduckgo.template, query);
}

const NOT_WEB = new Set([
  "about", "blob", "chrome", "data", "file", "ftp", "javascript", "mailto",
  "sms", "ssh", "tel", "view-source", "ws", "wss",
]);
const LOCAL = /^(?:localhost|[^/?#:@\s]+\.localhost|\[[\da-f:.]+\])(?::\d+)?(?=[/?#]|$)/i;
const IPV4 = /^\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?(?=[/?#]|$)/;
const PORT = /^[^/?#:@\s]+:\d+(?:[/?#]|$)/;
const DOTTED = /^[^.\s]+(?:\.[^.\s]+)+\.?$/;

/** Whether the text names a page. The desktop app refuses one that is not a web page. */
export function isAddress(raw: string): boolean {
  const text = raw.trim();
  if (/^(?:[a-z][a-z\d+.-]*:\/\/|https?:|\/\/)/i.test(text)) return true;
  if (/\s/.test(text)) {
    // A path of a local page can hold spaces, but words that only start with "localhost" are a search.
    return /^(?:localhost(?::\d+)?|\d{1,3}(?:\.\d{1,3}){3}:\d+)[/?#]/i.test(text);
  }
  if (LOCAL.test(text) || IPV4.test(text) || PORT.test(text)) return true;
  const scheme = /^([a-z][a-z\d+.-]*):/i.exec(text)?.[1];
  if (scheme) return NOT_WEB.has(scheme.toLowerCase());
  const authority = text.split(/[/?#]/, 1)[0] ?? "";
  // An e-mail address and a package version, such as react@19.2.0, are words to look for.
  if (authority.includes("@")) {
    const host = authority.slice(authority.lastIndexOf("@") + 1);
    return (authority.includes(":") && DOTTED.test(host.replace(/:\d+$/, ""))) || LOCAL.test(host);
  }
  return DOTTED.test(authority);
}

/** The full address of what `isAddress` accepts. A page of this computer has no certificate, so it gets http. */
export function pageAddress(raw: string): string {
  const text = raw.trim();
  const local = LOCAL.test(text) || IPV4.test(text) || /^localhost(?::\d+)?[/?#]/i.test(text);
  if (local) return `http://${text}`;
  const scheme = /^([a-z][a-z\d+.-]*):/i.exec(text)?.[1];
  if (/^[a-z][a-z\d+.-]*:\/\//i.test(text) || /^https?:/i.test(text)) return text;
  if (scheme && NOT_WEB.has(scheme.toLowerCase()) && !PORT.test(text)) return text;
  return `https://${text.replace(/^\/\//, "")}`;
}
