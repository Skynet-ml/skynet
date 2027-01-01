"use client";

import { useEngineOn } from "@/features/devices";
import { HOME_WIDGETS_ON } from "@/features/local-engine/types";
import { useHomeWidgets } from "../hooks/use-home-widgets";
import { HomeWidgetsSettings } from "./HomeWidgetsSettings";

function Section() {
  return (
    <div className="border-t border-border/40">
      <HomeWidgetsSettings {...useHomeWidgets()} />
    </div>
  );
}

/** The section without its switch. Nothing while the engine is off, which keeps the widgets. */
export function HomeWidgetsOfEngine() {
  return useEngineOn() ? <Section /> : null;
}

/** The Home screen widgets section of Settings, hidden while `HOME_WIDGETS_ON` is off. */
export function HomeWidgetsSection() {
  return HOME_WIDGETS_ON ? <HomeWidgetsOfEngine /> : null;
}
