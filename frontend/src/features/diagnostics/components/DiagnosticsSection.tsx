"use client";

import { useState } from "react";
import { toast } from "react-toastify";

import { EngineError, engineCall, useEngineRead } from "@/features/local-engine";
import type { DiagnosticsReport } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import type { HistoryWindow } from "../types";
import { DiagnosticsPanel } from "./DiagnosticsPanel";

const EVERY_MS = 5_000;
const readReport = (fresh: boolean) => engineCall<DiagnosticsReport>("diagnostics", "read", fresh);

/** Diagnostics of the chat engine. The engine measures only when this asks, so nothing runs while the tab is closed. */
export function DiagnosticsSection() {
  const { shown, data, failed, refreshing, reload } = useEngineRead(readReport, EVERY_MS);
  const [historyWindow, setHistoryWindow] = useState<HistoryWindow>(5);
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

  const oldest = data ? Date.parse(data.checkedAt) - historyWindow * 60_000 : 0;
  return (
    <DiagnosticsPanel
      data={
        data && {
          checkedAt: data.checkedAt,
          service: data.service,
          processes: [...data.processes],
          samples: data.samples.filter((sample) => Date.parse(sample.at) >= oldest),
          errors: data.errors && [...data.errors],
          logs: data.logs && [...data.logs],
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
    />
  );
}
