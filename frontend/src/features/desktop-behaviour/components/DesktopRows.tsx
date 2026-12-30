"use client";

import { screenText } from "@/shared/lib/screen-texts";
import { AppWindow, Bell, Keyboard, TerminalWindow, Trash } from "@/shared/ui/icons";
import { PrefSelect, PrefSwitch } from "@/shared/ui/pref-rows";
import type { DesktopRowsProps, QuitShortcut } from "../types";

const text = screenText("desktop_behaviour");

const QUIT: QuitShortcut[] = ["hold", "double-click", "direct"];
const SWITCHES = [
  { key: "askBeforeDelete", name: "ask_delete", icon: Trash },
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
        label={text("quit")}
        description={text("quit_description")}
        value={settings?.quitShortcut ?? null}
        options={QUIT.map((value) => ({ value, label: text(`quit_${value}`) }))}
        onChange={(quitShortcut) => onChange({ quitShortcut })}
      />
      {SWITCHES.map(({ key, name, icon }) => (
        <PrefSwitch
          key={key}
          icon={icon}
          label={text(name)}
          description={text(`${name}_description`)}
          checked={settings?.[key] ?? null}
          onChange={(on) => onChange({ [key]: on })}
        />
      ))}
    </>
  );
}
