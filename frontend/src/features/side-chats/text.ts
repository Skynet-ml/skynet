import { getActiveLocale } from "@/shared/lib/runtime-locale";

export type Texts = Record<string, { en: string; he: string }>;

let texts: Texts = {};

/** Give the screen its texts. At the join, `text` becomes `msg` and this goes away. */
export function provideTexts(next: Texts) {
  texts = next;
}

export function text(name: string): string {
  return texts[`side_chats.${name}`]?.[getActiveLocale() === "he" ? "he" : "en"] ?? name;
}
