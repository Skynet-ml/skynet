import { getActiveLocale } from "@/shared/lib/runtime-locale";

export type ScreenTexts = Record<string, { en: string; he: string }>;

let texts: ScreenTexts = {};

/** Give the new screens their texts. At the join, `text` becomes `msg` and this file goes away. */
export function provideScreenTexts(next: ScreenTexts) {
  texts = next;
}

/** The text function of one screen: `screenText("issues")("title")` reads `issues.title`. */
export const screenText =
  (prefix: string) =>
  (name: string, values: Record<string, string | number> = {}): string => {
    const found =
      texts[`${prefix}.${name}`]?.[getActiveLocale() === "he" ? "he" : "en"] ?? `${prefix}.${name}`;
    return found.replace(/\{(\w+)\}/g, (_, key: string) => String(values[key] ?? ""));
  };
