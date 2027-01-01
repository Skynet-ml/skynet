"use client";

import { useCallback, useState } from "react";
import { toast } from "react-toastify";

import { EngineError, engineCall, useEngineRead } from "@/features/local-engine";
import type { DiagnosticsHistory, DiagnosticsReport } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import type { HistoryWindow } from "../types";
import { DiagnosticsPanel } from "./DiagnosticsPanel";

const EVERY_MS = 5_000;
const readReport = (fresh: boolean) => engineCall<DiagnosticsReport>("diagnostics", "read", fresh);

/** Diagnostics of the chat engine. The engine measures only when this asks, so nothing runs while the tab is closed. */
export function DiagnosticsSection() {
  const { shown, data, failed, refreshing, reload } = useEngineRead(readReport, EVERY_MS);
  const [historyWindow, setHistoryWindow] = useState<HistoryWindow>(5);
  const readHistory = useCallback(
    () => engineCall<DiagnosticsHistory>("diagnostics", "history", historyWindow),
    [historyWindow],
  );
  const history = useEngineRead(readHistory, EVERY_MS);
  const [retryingMonitor, setRetryingMonitor] = useState(false);
  const [stopping, setStopping] = useState<number[]>([]);
  if (!shown) return null;

  const stop = async (pid: number) => {
    const startedAt = data?.processes.find((item) => item.pid === pid)?.startedAt;
    if (!startedAt) return;
    setStopping((pids) => [...pids, pid]);
    try {
      await engineCall("diagnostics", "stopProcess", pid, startedAt);
    } catch (error) {
      // It ended by itself first. The new list shows that.
      if (!(error instanceof EngineError && error.code === "not_found"))
        toast.error(msg("diagnostics.stop_failed"));
    }
    await reload();
    setStopping((pids) => pids.filter((item) => item !== pid));
  };
  const openLogs = () =>
    void engineCall("diagnostics", "openLogs").catch(() =>
      toast.error(msg("diagnostics.open_folder_failed")),
    );

  const retryMonitor = async () => {
    setRetryingMonitor(true);
    try {
      await engineCall("diagnostics", "retryMonitor");
    } catch {
      toast.error(msg("diagnostics.monitor_retry_failed"));
    }
    await history.reload();
    setRetryingMonitor(false);
  };

  // Without a monitor, the chart has only what this screen measured itself.
  const monitor = history.failed ? null : (history.data?.monitor ?? null);
  const measured = monitor?.sampledAt ? history.data!.points : null;
  const oldest = data ? Date.parse(data.checkedAt) - historyWindow * 60_000 : 0;
  return (
    <DiagnosticsPanel
      data={
        data && {
          checkedAt: data.checkedAt,
          service: data.service,
          processes: [...data.processes],
          samples: measured
            ? [...measured]
            : data.samples.filter((sample) => Date.parse(sample.at) >= oldest),
          heavy: measured ? [...history.data!.processes] : [],
          errors: data.errors && [...data.errors],
          logs: data.logs && [...data.logs],
          slowSteps: data.slowSteps,
          computer: data.computer,
          monitor,
        }
      }
      failed={failed}
      refreshing={refreshing}
      historyWindow={historyWindow}
      onHistoryWindowChange={setHistoryWindow}
      stopping={stopping}
      onRefresh={() => void reload(true)}
      onStop={(pid) => void stop(pid)}
      onOpenLogs={openLogs}
      onRetryMonitor={() => void retryMonitor()}
      retryingMonitor={retryingMonitor}
    />
  );
}
