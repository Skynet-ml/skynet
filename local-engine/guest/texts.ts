/** The texts of the pages. The build puts them in the page from Skynet's own catalogs (`guest_page.*`). */
export type Texts = (key: string, values?: Record<string, string | number>) => string;

/** Picks Hebrew or English from the browser, and turns the page to its direction. */
export function pageTexts(document: Document, languages: ReadonlyArray<string>): Texts {
  const catalogs = JSON.parse(document.getElementById("texts")!.textContent!) as Record<"he" | "en", Record<string, string>>;
  const language = /^(he|iw)\b/i.test(languages[0] ?? "") ? "he" : "en";
  document.documentElement.lang = language;
  document.documentElement.dir = language === "he" ? "rtl" : "ltr";
  return (key, values = {}) => catalogs[language][key]!.replace(/\{(\w+)\}/g, (_, name: string) => String(values[name]));
}
