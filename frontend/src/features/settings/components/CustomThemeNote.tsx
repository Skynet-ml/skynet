"use client";

import * as React from "react";

import { useStaleAccount } from "@/shared/hooks/use-cached-resource";
import { deleteAppTheme, getAppTheme } from "@/shared/lib/api";
import { parseCustomTheme } from "@/shared/lib/custom-theme";
import { msg } from "@/shared/lib/messages";
import { useColorTheme } from "@/shared/providers";
import { Palette } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SETTINGS_DESCRIPTION_CLASS } from "@/shared/ui/settings-row";
import { cancelDelete, deleteWithUndo, isDeleteHeld } from "@/shared/ui/undo-delete";
import { forgetColors, hideColors } from "../lib/color-removal";

/**
 * Settings → Appearance note while the assistant's custom colors are on, with
 * the one-click way back to the app's own colors. The colors go at once, and the
 * account forgets them when the Undo time ends. Shows nothing otherwise.
 */
export function CustomThemeNote() {
  const { customTheme, setCustomTheme } = useColorTheme();
  const stale = useStaleAccount();
  if (!customTheme) return null;

  const remove = (event: React.MouseEvent<HTMLElement>) => {
    const id = `colors:${crypto.randomUUID()}`;
    const dialog = event.currentTarget.closest<HTMLElement>("[role=dialog]");
    const started = deleteWithUndo({
      id,
      message: msg("settings.account.custom_theme.removed"),
      failed: msg("settings.account.custom_theme.remove_failed"),
      send: async () => {
        const now = parseCustomTheme((await getAppTheme()).custom_theme);
        if (!isDeleteHeld(id)) return;
        // New colors from another page or from a chat: they stay.
        if (now && JSON.stringify(now) !== JSON.stringify(customTheme)) return setCustomTheme(now);
        if (now) await deleteAppTheme();
        forgetColors();
      },
      event,
      focusAfter: () =>
        (dialog?.querySelector<HTMLElement>("[data-remove-colors]") ?? dialog)?.focus(),
    });
    if (!started) return;
    setCustomTheme(null);
    hideColors({ id, theme: customTheme, stale, replaced: () => cancelDelete(id) });
  };

  return (
    <div className="flex items-center gap-3 border-b border-border/40 py-3">
      <Palette className="size-4 text-muted-foreground shrink-0" aria-hidden="true" />
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="text-sm font-medium text-foreground">
          {customTheme.label
            ? msg("settings.account.custom_theme.named", { label: customTheme.label })
            : msg("settings.account.custom_theme.title")}
        </span>
        <span className={SETTINGS_DESCRIPTION_CLASS}>
          {msg("settings.account.custom_theme.subtitle")}
        </span>
      </div>
      <Button variant="outline" size="sm" data-remove-colors onClick={remove}>
        {msg("settings.account.custom_theme.remove")}
      </Button>
    </div>
  );
}
