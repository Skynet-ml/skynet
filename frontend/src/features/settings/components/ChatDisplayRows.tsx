"use client";

import {
  PANEL_MOTION_MAX,
  setDevicePrefs,
  useDevicePrefs,
  type DevicePrefs,
} from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";
import {
  ArrowsOut,
  Brain,
  Columns,
  Gauge,
  GitBranch,
  Globe,
  SidebarSimple,
  TextAlignLeft,
  Timer,
} from "@/shared/ui/icons";
import { NumberInput } from "@/shared/ui/number-input";
import { SettingsRow } from "@/shared/ui/settings-row";

import { PrefSelect, PrefSwitch } from "./PrefRows";

/** How the parts around a local chat look: previews, the side panel, effort and usage limits. */
export function ChatDisplayRows() {
  const prefs = useDevicePrefs();
  return (
    <>
      <PrefSelect<DevicePrefs["htmlPreviewWidth"]>
        icon={Globe}
        label={msg("settings.chat.preview_width")}
        description={msg("settings.chat.preview_width.description")}
        value={prefs.htmlPreviewWidth}
        options={[
          { value: "chat", label: msg("settings.chat.preview_width.chat"), icon: TextAlignLeft },
          { value: "wide", label: msg("settings.chat.width.wide"), icon: Columns },
          { value: "full", label: msg("settings.chat.width.full"), icon: ArrowsOut },
        ]}
        onChange={(htmlPreviewWidth) => setDevicePrefs({ htmlPreviewWidth })}
      />
      <PrefSelect<DevicePrefs["effortDisplay"]>
        icon={Brain}
        label={msg("settings.chat.effort_display")}
        description={msg("settings.chat.effort_display.description")}
        value={prefs.effortDisplay}
        options={[
          { value: "label", label: msg("settings.chat.effort_display.label") },
          { value: "bars", label: msg("settings.chat.effort_display.bars") },
        ]}
        onChange={(effortDisplay) => setDevicePrefs({ effortDisplay })}
      />
      <PrefSelect<DevicePrefs["usageLimitsAs"]>
        icon={Gauge}
        label={msg("settings.chat.limits_as")}
        description={msg("settings.chat.limits_as.description")}
        value={prefs.usageLimitsAs}
        options={[
          { value: "used", label: msg("settings.chat.limits_as.used") },
          { value: "left", label: msg("settings.chat.limits_as.left") },
        ]}
        onChange={(usageLimitsAs) => setDevicePrefs({ usageLimitsAs })}
      />
      <PrefSwitch
        icon={SidebarSimple}
        label={msg("settings.chat.same_panel_width")}
        description={msg("settings.chat.same_panel_width.description")}
        checked={prefs.samePanelWidth}
        onChange={(samePanelWidth) => setDevicePrefs({ samePanelWidth })}
      />
      <PrefSwitch
        icon={GitBranch}
        label={msg("settings.chat.keep_place")}
        description={msg("settings.chat.keep_place.description")}
        checked={prefs.keepChatPlace}
        onChange={(keepChatPlace) => setDevicePrefs({ keepChatPlace })}
      />
      <SettingsRow
        icon={Timer}
        label={msg("settings.chat.panel_motion")}
        description={msg("settings.chat.panel_motion.description")}
      >
        <span className="flex items-center gap-2">
          <NumberInput
            size="sm"
            min={0}
            max={PANEL_MOTION_MAX}
            step={20}
            value={prefs.panelMotion}
            aria-label={msg("settings.chat.panel_motion")}
            onChange={(panelMotion) => setDevicePrefs({ panelMotion })}
            className="w-28"
          />
          <span className="text-xs text-muted-foreground">
            {msg("settings.chat.panel_motion.unit")}
          </span>
        </span>
      </SettingsRow>
    </>
  );
}
