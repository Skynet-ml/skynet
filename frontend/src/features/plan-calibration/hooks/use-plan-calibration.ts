"use client";

import * as React from "react";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import type { ScheduleRule } from "@/shared/types/continuous";
import { CALIBRATION_POLL_MS, type CalibrationState, type CliSessionChat } from "../lib/calibration";

// The last state, kept across mounts, so the Budget step and Settings show it at once.
let lastState: CalibrationState | null = null;

const url = (path = "") => `${getRuntimeEnv().apiUrl}/local/plan-calibration${path}`;

async function fetchCalibration(): Promise<CalibrationState> {
  const res = await fetchWithAuthRetry(url(), { method: "GET" });
  if (!res.ok) throw new Error(`plan calibration ${res.status}`);
  return (await res.json()) as CalibrationState;
}

/** Start a calibration. `busy` means one already runs (409). */
export async function startCalibration(): Promise<"started" | "busy" | "error"> {
  const res = await fetchWithAuthRetry(url("/start"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ confirm: true }),
  });
  if (res.status === 409) return "busy";
  return res.ok ? "started" : "error";
}

/** Read the full chat of a CLI process that a start stops; the backend reads it by pid only. */
export async function fetchCliSessionChat(pid: number): Promise<CliSessionChat> {
  const res = await fetchWithAuthRetry(url(`/sessions/${pid}/chat`), { method: "GET" });
  if (!res.ok) throw new Error(`cli session chat ${res.status}`);
  return (await res.json()) as CliSessionChat;
}

/** Open a Claude CLI session that a start stops in the Claude app; the backend finds it by pid only. */
export async function openCliSession(pid: number): Promise<boolean> {
  const res = await fetchWithAuthRetry(url(`/sessions/${pid}/open`), { method: "POST" });
  return res.ok;
}

/** Stop the running calibration. */
export async function cancelCalibration(): Promise<boolean> {
  const res = await fetchWithAuthRetry(url("/cancel"), { method: "POST" });
  return res.ok;
}

/** Set how often the calibration runs again; `null` turns the schedule off. */
export async function setCalibrationSchedule(rule: ScheduleRule | null): Promise<boolean> {
  const res = await fetchWithAuthRetry(url("/schedule"), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ schedule: rule }),
  });
  return res.ok;
}

/**
 * The plan calibration state, read on mount and again every 3 s while a
 * calibration runs. Hosted builds never call the route: it exists only in
 * local mode. `reload` reads it again at once, for example after a start,
 * and resolves to the state it read, or null when the read fails.
 */
export function usePlanCalibration(): {
  state: CalibrationState | null;
  failed: boolean;
  reload: () => Promise<CalibrationState | null>;
} {
  const enabled = isLocalMode();
  const [state, setState] = React.useState<CalibrationState | null>(lastState);
  const [failed, setFailed] = React.useState(false);
  const request = React.useRef(0);

  // Resolves null when the read fails; a read a newer one replaced still returns what it read.
  const load = React.useCallback(async (): Promise<CalibrationState | null> => {
    if (!enabled) return null;
    const id = ++request.current;
    try {
      const next = await fetchCalibration();
      if (id !== request.current) return next;
      lastState = next;
      setState(next);
      setFailed(false);
      return next;
    } catch {
      if (id === request.current) setFailed(true);
      return null;
    }
  }, [enabled]);

  React.useEffect(() => {
    void load();
    // Drop an answer that arrives after unmount.
    return () => {
      request.current += 1;
    };
  }, [load]);

  const running = state?.status === "running";
  React.useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => void load(), CALIBRATION_POLL_MS);
    return () => window.clearInterval(timer);
  }, [running, load]);

  return { state, failed, reload: load };
}
