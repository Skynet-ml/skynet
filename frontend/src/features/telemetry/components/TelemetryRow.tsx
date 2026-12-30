"use client";

import { useState } from "react";

import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ChartBar } from "@/shared/ui/icons";
import { PrefSelect } from "@/shared/ui/pref-rows";
import type { TelemetryLevel, TelemetryRowProps } from "../types";


const LEVELS: TelemetryLevel[] = ["off", "minimal", "full"];

/** What the local chats send about their use. A higher level first says what it sends. */
export function TelemetryRow({ level, onChange }: TelemetryRowProps) {
  const [wanted, setWanted] = useState<TelemetryLevel>("minimal");
  const [asking, setAsking] = useState(false);
  const current = level ?? "off";
  return (
    <>
      <PrefSelect
        icon={ChartBar}
        label={msg("telemetry.label")}
        description={level ? msg(`telemetry.hint_${level}`) : undefined}
        value={level}
        options={LEVELS.map((value) => ({ value, label: msg(`telemetry.${value}`) }))}
        onChange={(next) => {
          if (LEVELS.indexOf(next) <= LEVELS.indexOf(current)) return onChange(next);
          setWanted(next);
          setAsking(true);
        }}
      />
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={msg("telemetry.confirm_title")}
        description={msg(`telemetry.hint_${wanted}`)}
        confirmLabel={msg("telemetry.confirm")}
        cancelLabel={msg("telemetry.cancel")}
        onConfirm={() => {
          setAsking(false);
          onChange(wanted);
        }}
      />
    </>
  );
}
