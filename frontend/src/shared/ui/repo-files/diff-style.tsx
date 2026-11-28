"use client";

// Sets the diff base colors for the chosen light and dark code themes. The
// derived surfaces (line and word tints) mix from them in globals.css; the
// other themes also get their lower tint shares here.
// It sits at the app root because the version browser's file tree colors a
// removed file name with the diff text color, outside any code view.

import { THEME_DIFF_TINTS, diffColors, useCodeAppearance } from "@/shared/lib/code-appearance";

const mixVar = (name: string, kind: string, share: number) =>
  `--diff-${kind}-${name}:color-mix(in srgb, var(--diff-${kind}) ${share}%, transparent);`;

const vars = (mode: "light" | "dark", id: string) => {
  const [added, removed] = diffColors(mode, id);
  const tints = THEME_DIFF_TINTS[mode];
  const mixes = (["added", "removed"] as const)
    .map(
      (kind) => mixVar("bg", kind, tints[kind].bg) + mixVar("emphasis", kind, tints[kind].emphasis),
    )
    .join("");
  return `--diff-added:${added};--diff-removed:${removed};${mixes}`;
};

/** Write the diff color rule for the chosen code themes; the Skynet defaults need none. */
export function DiffColorStyle() {
  const { light, dark } = useCodeAppearance();
  const rules: string[] = [];
  if (light !== "skynet") rules.push(`html:not(.dark){${vars("light", light)}}`);
  if (dark !== "skynet") rules.push(`html.dark{${vars("dark", dark)}}`);
  return rules.length ? <style>{rules.join("\n")}</style> : null;
}
