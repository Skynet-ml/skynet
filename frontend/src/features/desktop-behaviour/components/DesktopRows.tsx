"use client";

import { msg } from "@/shared/lib/messages";
import { AppWindow, Archive, Bell, Keyboard, PushPinSlash, TerminalWindow, Trash } from "@/shared/ui/icons";
import { PrefSelect, PrefSwitch } from "@/shared/ui/pref-rows";
import type { DesktopRowsProps, QuitShortcut } from "../types";


const QUIT: QuitShortcut[] = ["hold", "double-click", "direct"];
const SWITCHES = [
  { key: "askBeforeDelete", name: "ask_delete", icon: Trash },
  { key: "askBeforeArchive", name: "ask_archive", icon: Archive },
  { key: "askBeforeUnpin", name: "ask_unpin", icon: PushPinSlash },
  { key: "askBeforeTerminalClose", name: "ask_terminal", icon: TerminalWindow },
  { key: "stayInMenuBar", name: "menu_bar", icon: AppWindow },
  { key: "badge", name: "badge", icon: Bell },
] as const;

/** How the installed app quits, asks and shows itself. Not for the web app. */
export function DesktopRows({ settings, onChange }: DesktopRowsProps) {
  return (
    <>
      <PrefSelect
        icon={Keyboard}
        label={msg("desktop_behaviour.quit")}
        description={msg("desktop_behaviour.quit_description")}
        value={settings?.quitShortcut ?? null}
        options={QUIT.map((value) => ({ value, label: msg(`desktop_behaviour.quit_${value}`) }))}
        onChange={(quitShortcut) => onChange({ quitShortcut })}
      />
      {SWITCHES.map(({ key, name, icon }) => (
        <PrefSwitch
          key={key}
          icon={icon}
          label={msg(`desktop_behaviour.${name}`)}
          description={msg(`desktop_behaviour.${name}_description`)}
          // An older app does not know the newest questions: they are off there.
          checked={settings && (settings[key] ?? false)}
          onChange={(on) => onChange({ [key]: on })}
        />
      ))}
    </>
  );
}
