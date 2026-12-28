import { useCallback, useEffect, useState } from "react";

import { ACCOUNTS_CHANGED_EVENT, PROVIDERS_CHANGED_EVENT } from "@/features/local-runtime";
import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";

import type { RunCliRow } from "../lib/run-cli";

const RUN_CLIS_PATH = "/local/run-clis";

export interface RunClis {
  status: "off" | "loading" | "ready" | "error";
  rows: RunCliRow[];
  reload: () => void;
  /** The first read's progress; null while there is nothing to wait for. */
  wait: Wait | null;
}

// The server asks every CLI, so a read takes seconds. A screen that opens again
// shows the last list at once while a new read runs.
let lastRows: RunCliRow[] | null = null;

/** One listed CLI, or null when the entry names none. */
function toRow(value: Partial<RunCliRow> | null): RunCliRow | null {
  if (!value?.id) return null;
  return {
    id: value.id,
    label: value.label || value.id,
    available: value.available === true,
    signed_in: value.signed_in ?? null,
    models: value.models ?? [],
    efforts: value.efforts ?? [],
    setup: value.setup ?? {},
  };
}

/**
 * The CLIs on this Mac that can run an optimization, with their models,
 * efforts and the setup parts that each one can turn off.
 *
 * Args:
 *   active: Whether the screen shows them. Only the Mac app reads the list.
 */
export function useRunClis(active: boolean): RunClis {
  const enabled = active && isLocalMode();
  const [attempt, setAttempt] = useState(0);
  const [loaded, setLoaded] = useState<Pick<RunClis, "status" | "rows">>(() =>
    lastRows ? { status: "ready", rows: lastRows } : { status: "loading", rows: [] },
  );
  const reload = useCallback(() => setAttempt((count) => count + 1), []);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    const finish = (next: Pick<RunClis, "status" | "rows">) => {
      if (!cancelled) setLoaded(next);
    };
    fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}${RUN_CLIS_PATH}`, { method: "GET" })
      .then(async (res) => {
        if (!res.ok) return finish({ status: "error", rows: [] });
        const body = (await res.json()) as { clis?: Array<Partial<RunCliRow>> };
        const rows = (body.clis ?? []).map(toRow).filter((row) => row !== null);
        lastRows = rows;
        finish({ status: "ready", rows });
      })
      .catch(() => finish({ status: "error", rows: [] }));
    return () => {
      cancelled = true;
    };
  }, [enabled, attempt]);

  // A sign-in, a sign-out or an install anywhere in the app changes what the list says.
  useEffect(() => {
    if (!enabled) return;
    const events = [PROVIDERS_CHANGED_EVENT, ACCOUNTS_CHANGED_EVENT];
    for (const event of events) window.addEventListener(event, reload);
    return () => {
      for (const event of events) window.removeEventListener(event, reload);
    };
  }, [enabled, reload]);

  const wait = useWait({
    key: "run-clis",
    active: enabled && loaded.status === "loading",
    subject: attempt,
    failed: loaded.status !== "ready",
  });

  return enabled ? { ...loaded, reload, wait } : { status: "off", rows: [], reload, wait: null };
}
