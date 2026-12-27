"use client";

import type { ComponentType } from "react";
import dynamic from "next/dynamic";
import type { Locale } from "@/shared/lib/locale";

// globals.css gives a locale at most one of these families, and gives every
// other locale none. Their 349 @font-face rules are 91 KB gzip, so a page must
// not wait for the lists that its text cannot use.
const JP = dynamic(() => import("./noto-sans-jp"));
const KR = dynamic(() => import("./noto-sans-kr"));
const SC = dynamic(() => import("./noto-sans-sc"));

const FONT_BY_LOCALE: Partial<Record<Locale, ComponentType>> = {
  ja: JP,
  ko: KR,
  "zh-Hans": SC,
  yue: SC,
};

/** Adds the font list of a Japanese, Korean or Chinese page as a blocking stylesheet. */
export function CjkFonts({ locale }: { locale: Locale }) {
  const Font = FONT_BY_LOCALE[locale];
  return Font ? <Font /> : null;
}
