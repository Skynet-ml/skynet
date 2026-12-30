"use client";

import { useState } from "react";

import { screenText } from "@/shared/lib/screen-texts";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ChartBar } from "@/shared/ui/icons";
import { PrefSelect } from "@/shared/ui/pref-rows";
import type { TelemetryLevel, TelemetryRowProps } from "../types";

const text = screenText("telemetry");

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
        label={text("label")}
        description={level ? text(`hint_${level}`) : undefined}
        value={level}
        options={LEVELS.map((value) => ({ value, label: text(value) }))}
        onChange={(next) => {
          if (LEVELS.indexOf(next) <= LEVELS.indexOf(current)) return onChange(next);
          setWanted(next);
          setAsking(true);
        }}
      />
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={text("confirm_title")}
        description={text(`hint_${wanted}`)}
        confirmLabel={text("confirm")}
        cancelLabel={text("cancel")}
        onConfirm={() => {
          setAsking(false);
          onChange(wanted);
        }}
      />
    </>
  );
}
