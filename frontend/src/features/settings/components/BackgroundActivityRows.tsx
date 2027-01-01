"use client";

import { engineCall } from "@/features/local-engine";
import type { ActivityPolicy, BackgroundActivity } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { useLocale } from "@/shared/providers";
import {
  AppWindow,
  ArrowClockwise,
  Gauge,
  GitBranch,
  Lightning,
  Lock,
  Moon,
  User,
  type Icon,
} from "@/shared/ui/icons";

import { useEngineSetting } from "../hooks/use-engine-setting";
import { EngineLoadFailed } from "./EngineLoadFailed";
import { PrefSelect, PrefSwitch } from "./PrefRows";

type Interval = "gitFetchSeconds" | "accountCheckSeconds" | "powerCheckSeconds" | "idlePowerCheckSeconds";

type Pause = "pauseWhenLocked" | "pauseOnLowPower" | "pauseOnClientLowPower" | "pauseOnBattery";

const CHOICES: Record<Interval, number[]> = {
  gitFetchSeconds: [0, 15, 30, 60, 300, 900],
  accountCheckSeconds: [30, 60, 300, 900, 1800],
  powerCheckSeconds: [15, 30, 60, 300],
  idlePowerCheckSeconds: [60, 120, 300, 600, 1800],
};

/** An interval in the user's language, for example "30 seconds"; 0 is off. */
function intervalText(seconds: number, locale: string): string {
  if (seconds === 0) return msg("settings.activity.off");
  const [count, unit] = seconds % 60 ? [seconds, "second"] : [seconds / 60, "minute"];
  return new Intl.NumberFormat(locale, { style: "unit", unit, unitDisplay: "long" }).format(count);
}

/** How often the engine works in the background, and each interval of an own level. Nothing without the engine. */
export function BackgroundActivityRows() {
  const { locale } = useLocale();
  const engine = useEngineSetting<BackgroundActivity>("keepAwake", "activity");
  const { value, change } = engine;
  if (!engine.shown) return null;
  if (engine.failed)
    return <EngineLoadFailed busy={engine.refreshing} onRetry={() => void engine.reload()} />;
  const rows: Array<{ name: Interval; icon: Icon; label: string }> = [
    { name: "gitFetchSeconds", icon: GitBranch, label: msg("settings.activity.git") },
    { name: "accountCheckSeconds", icon: User, label: msg("settings.activity.accounts") },
    { name: "powerCheckSeconds", icon: ArrowClockwise, label: msg("settings.activity.power") },
    { name: "idlePowerCheckSeconds", icon: Moon, label: msg("settings.activity.idle_power") },
  ];
  const pauses: Array<{ name: Pause; icon: Icon; label: string; description: string }> = [
    {
      name: "pauseWhenLocked",
      icon: Lock,
      label: msg("settings.activity.pause_locked"),
      description: msg("settings.activity.pause_locked.description"),
    },
    {
      name: "pauseOnLowPower",
      icon: Moon,
      label: msg("settings.activity.pause_low_power"),
      description: msg("settings.activity.pause_low_power.description"),
    },
    {
      name: "pauseOnClientLowPower",
      icon: AppWindow,
      label: msg("settings.activity.pause_client_low_power"),
      description: msg("settings.activity.pause_client_low_power.description"),
    },
    {
      name: "pauseOnBattery",
      icon: Lightning,
      label: msg("settings.activity.pause_battery"),
      description: msg("settings.activity.pause_battery.description"),
    },
  ];
  const save = (next: BackgroundActivity) =>
    void change(next, () => engineCall("keepAwake", "setActivity", next));
  return (
    <>
      <PrefSelect<ActivityPolicy | "custom">
        icon={Gauge}
        label={msg("settings.activity.level")}
        description={msg("settings.activity.level.description")}
        value={value && value.level}
        options={[
          { value: "balanced", label: msg("settings.activity.balanced") },
          { value: "performance", label: msg("settings.activity.performance") },
          { value: "battery-saver", label: msg("settings.activity.battery") },
          { value: "custom", label: msg("settings.activity.custom") },
        ]}
        onChange={(level) => {
          const next = { ...value!, level };
          void change(next, () =>
            engineCall("keepAwake", "setActivity", level === "custom" ? next : { level }),
          );
        }}
      />
      {value?.level === "custom" &&
        rows.map(({ name, icon, label }) => (
          <PrefSelect
            key={name}
            icon={icon}
            label={label}
            value={String(value[name])}
            // An interval that another program set stays in the menu.
            options={[...new Set([...CHOICES[name], value[name]])]
              .sort((a, b) => a - b)
              .map((seconds) => ({
                value: String(seconds),
                label: intervalText(seconds, locale),
              }))}
            onChange={(picked) => save({ ...value, [name]: Number(picked) })}
          />
        ))}
      {value?.level === "custom" && (
        <PrefSwitch
          icon={AppWindow}
          label={msg("settings.activity.behind")}
          description={msg("settings.activity.behind.description")}
          checked={value.policy === "performance"}
          onChange={(on) => save({ ...value, policy: on ? "performance" : "balanced" })}
        />
      )}
      {value?.level === "custom" &&
        pauses.map(({ name, ...row }) => (
          <PrefSwitch
            key={name}
            {...row}
            checked={value[name]}
            onChange={(on) => save({ ...value, [name]: on })}
          />
        ))}
    </>
  );
}
