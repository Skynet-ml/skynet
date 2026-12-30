import { getActiveLocale } from "@/shared/lib/runtime-locale";

export type Texts = Record<string, { en: string; he: string }>;

let texts: Texts = {};

/** Give this feature its texts. At the join they go into the catalogs, and `msg` replaces this file. */
export function provideTexts(next: Texts): void {
  texts = next;
}

/** One text of this feature. An unknown name shows itself, so a missing text is easy to see. */
export function text(name: string): string {
  return texts[`organise_chats.${name}`]?.[getActiveLocale() === "he" ? "he" : "en"] ?? name;
}
