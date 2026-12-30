"use client";

import * as React from "react";

import { useSettingsModal } from "@/features/settings";
import { msg } from "@/shared/lib/messages";
import { DeviceMobile } from "@/shared/ui/icons";
import { SettingsHeading } from "@/shared/ui/settings-row";

import { useDevices } from "../hooks/use-devices";
import { useEngineOn } from "../hooks/use-engine-on";
import { DevicesSettings } from "./DevicesSettings";

/** The focus target that brings Settings to this section. */
export const DEVICES_FOCUS = "devices";

function Section() {
  const { load, devices, platforms, agentsAllowed, allowAgents, actions } = useDevices({});
  const { targetFocus, clearFocus } = useSettingsModal();
  const heading = React.useRef<HTMLElement>(null);
  React.useEffect(() => {
    if (targetFocus !== DEVICES_FOCUS) return;
    heading.current?.scrollIntoView({ block: "start" });
    clearFocus();
  }, [targetFocus, clearFocus]);
  return (
    <section
      ref={heading}
      aria-labelledby="settings-devices"
      className="border-t border-border/40 pt-4"
    >
      <SettingsHeading icon={DeviceMobile} id="settings-devices">
        {msg("devices.title")}
      </SettingsHeading>
      <DevicesSettings
        load={load}
        devices={devices}
        platforms={platforms}
        agentsAllowed={agentsAllowed}
        onAgentsAllowed={allowAgents}
        actions={actions}
      />
    </section>
  );
}

/** The Devices section of Settings. Nothing while the engine is off, which has the device support. */
export function DevicesSection() {
  return useEngineOn() ? <Section /> : null;
}
