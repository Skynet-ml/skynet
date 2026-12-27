import * as React from "react";

import type { CustomTheme } from "@/shared/lib/custom-theme";
import { useColorTheme } from "@/shared/providers";
import { useHeldDeletes } from "@/shared/ui/undo-delete";

/** Colors that went off the screen with a delete that can still be taken back. */
interface HiddenColors {
  /** The id of the delete. */
  id: string;
  theme: CustomTheme;
  /** True once another account took over the page. */
  stale: () => boolean;
  /** Called when new colors come before the delete goes out. */
  replaced?: () => void;
}

// Outside React, as the settings tab of the delete can close in the Undo time.
let hidden: HiddenColors | null = null;

/** Remember the colors that a delete takes off the screen, so Undo can bring them back. */
export function hideColors(colors: HiddenColors): void {
  hidden = colors;
}

/** The server has no colors now, so none come back. */
export function forgetColors(): void {
  hidden = null;
}

/**
 * Bring hidden colors back when their delete is taken back or refused. Colors that
 * come meanwhile, from a mod or from a chat, stay.
 */
export function useHiddenColors(): void {
  const { customTheme, setCustomTheme } = useColorTheme();
  const held = useHeldDeletes();
  React.useEffect(() => {
    if (!hidden) return;
    const { id, theme, stale, replaced } = hidden;
    if (customTheme) {
      hidden = null;
      replaced?.();
    } else if (!held.has(id)) {
      hidden = null;
      if (!stale()) setCustomTheme(theme);
    }
  }, [customTheme, held, setCustomTheme]);
}
