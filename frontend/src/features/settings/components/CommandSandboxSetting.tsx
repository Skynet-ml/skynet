"use client";

import { isLocalMode } from "@/shared/lib/runtime-env";
import { msg } from "@/shared/lib/messages";
import { TerminalWindow } from "@/shared/ui/icons";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";

import { useUserPrefs } from "../hooks/use-user-prefs";

/** Whether the Skynet agent's commands on this Mac run in the OS sandbox. Only the Mac app runs commands on the host. */
export function CommandSandboxSetting() {
  const { prefs, setPref } = useUserPrefs();
  if (!isLocalMode()) return null;
  return (
    <SettingsRow
      inline
      icon={TerminalWindow}
      label={<span id="settings-command-sandbox">{msg("settings.agent.command_sandbox.label")}</span>}
      description={
        <span id="settings-command-sandbox-hint">
          {msg("settings.agent.command_sandbox.description")}
        </span>
      }
    >
      <Switch
        checked={prefs.agentCommandSandbox}
        onCheckedChange={(next) => setPref("agentCommandSandbox", next)}
        aria-labelledby="settings-command-sandbox"
        aria-describedby="settings-command-sandbox-hint"
      />
    </SettingsRow>
  );
}
