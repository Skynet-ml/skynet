"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { useManagedPolicy } from "@/features/managed-policy";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ChartBar } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { PrefSelect } from "@/shared/ui/pref-rows";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import type { TelemetryLevel, TelemetryRowProps } from "../types";

const LEVELS: TelemetryLevel[] = ["off", "minimal", "full"];

/** Who gets the data. Without a receiver the app only saves the choice. */
interface Receiver {
  receiver?: string | null;
  level?: TelemetryLevel;
}

async function dataReceiver(init: RequestInit): Promise<Receiver> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/data-receiver`, init);
  if (!res.ok) throw new Error(`Usage data setting failed: ${res.status}`);
  return (await res.json()) as Receiver;
}

/** What the local chats send about their use, and to whom. A higher level first says what it sends. */
export function TelemetryRow({ level: saved, onChange }: TelemetryRowProps) {
  const [to, setTo] = useState<Receiver | null>(null);
  const [failed, setFailed] = useState<"load" | "save" | null>(null);
  const [wanted, setWanted] = useState<TelemetryLevel>("minimal");
  const [asking, setAsking] = useState(false);
  // Counts the requests, so an old answer never replaces a newer one.
  const latest = useRef(0);

  const ask = useCallback(async (init: RequestInit, onFail: "load" | "save") => {
    const mine = ++latest.current;
    setFailed(null);
    try {
      const next = await dataReceiver(init);
      if (mine !== latest.current) return false;
      setTo(next);
      return true;
    } catch {
      if (mine === latest.current) setFailed(onFail);
      return false;
    }
  }, []);
  useEffect(() => {
    void ask({ method: "GET" }, "load");
    return () => {
      latest.current += 1;
    };
  }, [ask]);

  const host = to?.receiver;
  // With a receiver only its own level counts: a choice from before it existed never starts the sending.
  // The backend asks the policy before each send, so a computer with this limit sends nothing.
  const forbidden = useManagedPolicy("limits.telemetry") !== null;
  const level = forbidden ? "off" : to && (host ? (to.level ?? "off") : saved);
  const hint = (of: TelemetryLevel) =>
    of === "off"
      ? msg("telemetry.hint_off")
      : `${host ? formatMsg("telemetry.sends_to", { host }) : msg("telemetry.not_yet")} ${msg(`telemetry.fields_${of}`)}`;

  const change = async (next: TelemetryLevel) => {
    if (host) {
      const init = {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ level: next }),
      };
      if (!(await ask(init, "save"))) return;
    }
    onChange(next);
  };
  if (failed === "load") {
    return (
      <div className="space-y-2">
        <SettingsRow icon={ChartBar} label={msg("telemetry.label")}>
          {null}
        </SettingsRow>
        <InlineErrorRow
          message={msg("telemetry.load_failed")}
          action={
            <Button size="xs" variant="outline" onClick={() => void ask({ method: "GET" }, "load")}>
              {msg("telemetry.retry")}
            </Button>
          }
        />
      </div>
    );
  }
  return (
    <div className="space-y-2">
      <PrefSelect
        icon={ChartBar}
        label={msg("telemetry.label")}
        description={level ? hint(level) : undefined}
        value={level}
        options={LEVELS.map((value) => ({ value, label: msg(`telemetry.${value}`) }))}
        onChange={(next) => {
          if (LEVELS.indexOf(next) <= LEVELS.indexOf(level ?? "off")) return void change(next);
          setWanted(next);
          setAsking(true);
        }}
      />
      {failed && <InlineErrorRow message={msg("telemetry.save_failed")} />}
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={msg(host ? "telemetry.confirm_send_title" : "telemetry.confirm_title")}
        description={hint(wanted)}
        confirmLabel={msg(host ? "telemetry.confirm_send" : "telemetry.confirm")}
        cancelLabel={msg("telemetry.cancel")}
        onConfirm={() => {
          setAsking(false);
          void change(wanted);
        }}
      />
    </div>
  );
}
