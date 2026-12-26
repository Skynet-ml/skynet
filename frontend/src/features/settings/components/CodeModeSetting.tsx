"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { FileJs } from "@/shared/ui/icons";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";

import { useUserPrefs } from "../hooks/use-user-prefs";

/** Whether the agent may run its tools from a script. New chats, and CLIs with their own code mode, use the new value; the first use asks once. */
export function CodeModeSetting() {
  const { prefs, setPref } = useUserPrefs();
  const [asking, setAsking] = React.useState(false);
  return (
    <SettingsRow
      inline
      icon={FileJs}
      label={<span id="settings-code-mode">{msg("settings.agent.code_mode.label")}</span>}
      description={
        <span id="settings-code-mode-hint">{msg("settings.agent.code_mode.description")}</span>
      }
    >
      <Switch
        checked={prefs.agentCodeMode}
        onCheckedChange={(next) => {
          if (next && !prefs.agentCodeModeConfirmed) setAsking(true);
          else setPref("agentCodeMode", next);
        }}
        aria-labelledby="settings-code-mode"
        aria-describedby="settings-code-mode-hint"
      />
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={msg("settings.agent.code_mode.confirm_title")}
        description={msg("settings.agent.code_mode.confirm_body")}
        confirmLabel={msg("settings.agent.code_mode.confirm")}
        cancelLabel={msg("settings.secrets.cancel")}
        onConfirm={() => {
          setPref("agentCodeModeConfirmed", true);
          setPref("agentCodeMode", true);
          setAsking(false);
        }}
      />
    </SettingsRow>
  );
}
