"use client";

import { msg } from "@/shared/lib/messages";
import { Rabbit } from "@/shared/ui/icons";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";

import { useUserPrefs } from "../hooks/use-user-prefs";

/** Whether safe tool calls may start while the model still writes; the next message uses the new value. */
export function EarlyCallsSetting() {
  const { prefs, setPref } = useUserPrefs();
  return (
    <SettingsRow
      icon={Rabbit}
      label={<span id="settings-early-calls">{msg("settings.agent.early_calls.label")}</span>}
      description={
        <span id="settings-early-calls-hint">{msg("settings.agent.early_calls.description")}</span>
      }
    >
      <Switch
        checked={prefs.agentEarlyCalls}
        onCheckedChange={(next) => setPref("agentEarlyCalls", next)}
        aria-labelledby="settings-early-calls"
        aria-describedby="settings-early-calls-hint"
      />
    </SettingsRow>
  );
}
