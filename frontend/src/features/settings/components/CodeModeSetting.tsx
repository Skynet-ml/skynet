"use client";

import { msg } from "@/shared/lib/messages";
import { BracketsCurly } from "@/shared/ui/icons";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";

import { useUserPrefs } from "../hooks/use-user-prefs";

/** Whether the agent may run its tools from a script; the next message uses the new value. */
export function CodeModeSetting() {
  const { prefs, setPref } = useUserPrefs();
  return (
    <SettingsRow
      icon={BracketsCurly}
      label={<span id="settings-code-mode">{msg("settings.agent.code_mode.label")}</span>}
      description={
        <span id="settings-code-mode-hint">{msg("settings.agent.code_mode.description")}</span>
      }
    >
      <Switch
        checked={prefs.agentCodeMode}
        onCheckedChange={(next) => setPref("agentCodeMode", next)}
        aria-labelledby="settings-code-mode"
        aria-describedby="settings-code-mode-hint"
      />
    </SettingsRow>
  );
}
