"use client";

// Sets the diff base colors for the chosen light and dark code themes. The
// derived surfaces (line and word tints) mix from them in globals.css.
// It sits at the app root because the version browser's file tree colors a
// removed file name with the diff text color, outside any code view.

import { diffColors, useCodeAppearance } from "@/shared/lib/code-appearance";

const vars = ([added, removed]: readonly [string, string]) =>
  `--diff-added:${added};--diff-removed:${removed};`;

/** Write the diff color rule for the chosen code themes; the Skynet defaults need none. */
export function DiffColorStyle() {
  const { light, dark } = useCodeAppearance();
  const rules: string[] = [];
  if (light !== "skynet") rules.push(`html:not(.dark){${vars(diffColors("light", light))}}`);
  if (dark !== "skynet") rules.push(`html.dark{${vars(diffColors("dark", dark))}}`);
  return rules.length ? <style>{rules.join("\n")}</style> : null;
}
