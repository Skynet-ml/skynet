"use client";

// Sets the diff base colors for the chosen light and dark code themes. The
// derived surfaces (line and word tints) mix from them in globals.css; the
// other themes also get their lower tint shares here.
// It sits at the app root because the version browser's file tree colors a
// removed file name with the diff text color, outside any code view.

import { diffColorRules, useCodeAppearance } from "@/shared/lib/code-appearance";
import { useDevicePrefs } from "@/shared/lib/device-prefs";

/** Write the diff color rule for the chosen code themes; the Skynet defaults need none. */
export function DiffColorStyle() {
  const { light, dark } = useCodeAppearance();
  const { diffHues } = useDevicePrefs();
  const rules = diffColorRules(light, dark, diffHues);
  return rules ? <style>{rules}</style> : null;
}
