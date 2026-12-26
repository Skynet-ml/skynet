"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { useStaleAccount } from "@/shared/hooks/use-cached-resource";
import { deleteAppTheme } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { useColorTheme } from "@/shared/providers";
import { Palette } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SETTINGS_DESCRIPTION_CLASS } from "@/shared/ui/settings-row";

/**
 * Settings → Appearance note while the assistant's custom colors are on, with
 * the one-click way back to the app's own colors. Shows nothing otherwise.
 */
export function CustomThemeNote() {
  const { customTheme, setCustomTheme } = useColorTheme();
  const stale = useStaleAccount();
  const [removing, setRemoving] = React.useState(false);
  if (!customTheme) return null;

  const remove = () => {
    setRemoving(true);
    deleteAppTheme()
      // A late answer for the former account must not change the next one.
      .then(() => {
        if (!stale()) setCustomTheme(null);
      })
      .catch((err: unknown) => {
        if (!stale()) toast.error(userErrorMessage(err));
      })
      .finally(() => setRemoving(false));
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
      <Button variant="outline" size="sm" onClick={remove} disabled={removing}>
        {msg("settings.account.custom_theme.remove")}
      </Button>
    </div>
  );
}
