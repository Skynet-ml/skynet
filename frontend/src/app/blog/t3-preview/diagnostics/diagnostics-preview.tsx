"use client";

import { useEffect, useMemo, useState } from "react";
import { toast } from "react-toastify";

import { DiagnosticsPanel, type DiagnosticsData, type HistoryWindow } from "@/features/diagnostics";
import type { ScreenTexts } from "@/shared/lib/screen-texts";
import { PreviewFrame, type PreviewState } from "../preview-frame";
import sample from "./diagnostics-sample.json";

export function DiagnosticsPreview({ texts, now }: { texts: ScreenTexts; now: number }) {
  return (
    <PreviewFrame
      texts={texts}
      cases={sample.cases}
      states={["ready", "loading", "failed", "empty", "long"]}
    >
      {({ state, current, he }) => (
        <Screen now={now} view={state} healthy={current === "healthy"} he={he} />
      )}
    </PreviewFrame>
  );
}

function sampleData(
  now: number,
  minutes: HistoryWindow,
  view: PreviewState,
  healthy: boolean,
): DiagnosticsData {
  const at = (minutesAgo: number) => new Date(now - minutesAgo * 60_000).toISOString();
  const long = view === "long";
  const empty = view === "empty";
  const logs = Array.from({ length: long ? 20 : 1 }, () => sample.logs).flat();
  return {
    checkedAt: at(0),
    service: { version: "1.42.2", system: "macOS 27.2 (arm64)", pid: 4120, startedAt: at(190) },
    processes: (long
      ? [0, 1, 2, 3].flatMap((n) => sample.processes.map((p) => ({ ...p, pid: p.pid + n * 500 })))
      : sample.processes
    ).filter((item) => !empty || !item.canStop),
    samples: empty
      ? []
      : Array.from({ length: 40 }, (_, i) => ({
          at: at(minutes * (1 - i / 39)),
          cpu: 38 + 22 * Math.sin(i / 4) + 9 * Math.sin(i * 1.7),
          memoryBytes: (1180 + i * 5 + 60 * Math.sin(i / 6)) * 1024 ** 2,
        })),
    errors:
      healthy || empty
        ? []
        : sample.errors.map(({ ago, ...item }) => ({
            ...item,
            lastAt: at(ago),
            message: long ? `${item.message} ${"nested/".repeat(30)}` : item.message,
          })),
    logs: empty
      ? []
      : logs
          .filter((line) => !healthy || line.level !== "error")
          .map((line, i) => ({
            id: String(i),
            at: at(60 - (i * 60) / logs.length),
            message: line.message,
            level: line.level as "info" | "warning" | "error",
          })),
  };
}

function Screen({
  now,
  view,
  healthy,
  he,
}: {
  now: number;
  view: PreviewState;
  healthy: boolean;
  he: boolean;
}) {
  const toasts = sample.toasts[he ? "he" : "en"];
  const [checkedAt, setCheckedAt] = useState(now);
  const [minutes, setMinutes] = useState<HistoryWindow>(15);
  const [refreshing, setRefreshing] = useState(false);
  const [fixed, setFixed] = useState(false);
  const [stopping, setStopping] = useState<number[]>([]);
  const [gone, setGone] = useState<number[]>([]);

  useEffect(() => {
    if (!refreshing) return undefined;
    const timer = window.setTimeout(() => {
      setCheckedAt(Date.now());
      setRefreshing(false);
      setFixed(true);
    }, 700);
    return () => window.clearTimeout(timer);
  }, [refreshing]);
  useEffect(() => {
    if (stopping.length === 0) return undefined;
    const timer = window.setTimeout(() => {
      setGone((pids) => [...pids, ...stopping]);
      setStopping([]);
    }, 900);
    return () => window.clearTimeout(timer);
  }, [stopping]);

  const failed = view === "failed" && !fixed;
  const data = useMemo(() => {
    const all = sampleData(checkedAt, minutes, view, healthy);
    return { ...all, processes: all.processes.filter((item) => !gone.includes(item.pid)) };
  }, [checkedAt, minutes, view, healthy, gone]);
  return (
    <div className="mx-auto max-w-3xl p-4 md:p-8">
      <DiagnosticsPanel
        data={failed || view === "loading" ? null : data}
        failed={failed}
        refreshing={refreshing}
        historyWindow={minutes}
        onHistoryWindowChange={setMinutes}
        stopping={stopping}
        onRefresh={() => setRefreshing(true)}
        onStop={(pid) => setStopping((pids) => [...pids, pid])}
        onOpenLogs={() => toast(toasts.logs)}
        onCopied={() => toast.success(toasts.copied)}
      />
    </div>
  );
}
