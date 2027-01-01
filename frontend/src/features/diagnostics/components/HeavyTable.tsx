"use client";

import { formatBytes, formatDuration } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { SortableTable } from "@/shared/ui/sortable-table";
import type { HeavyProcess } from "../types";

const percent = (value: number) => `${value.toFixed(1)}%`;

/** What each process used in the time of the chart, also a process that ended. */
export function HeavyTable({ processes }: { processes: HeavyProcess[] }) {
  return (
    <SortableTable<HeavyProcess>
      rows={processes}
      rowKey={(row) => row.id}
      exportName="skynet-process-history"
      initialSort="cpuSeconds"
      initialDir="desc"
      columns={[
        { key: "name", label: msg("diagnostics.name"), className: "font-medium" },
        {
          key: "cpuSeconds",
          label: msg("diagnostics.cpu_time"),
          render: (row) => formatDuration(row.cpuSeconds),
        },
        { key: "cpu", label: msg("diagnostics.cpu_now"), render: (row) => percent(row.cpu) },
        {
          key: "averageCpu",
          label: msg("diagnostics.cpu_average"),
          render: (row) => percent(row.averageCpu),
        },
        {
          key: "peakCpu",
          label: msg("diagnostics.cpu_peak"),
          render: (row) => percent(row.peakCpu),
        },
        {
          key: "peakMemoryBytes",
          label: msg("diagnostics.memory_peak"),
          render: (row) => formatBytes(row.peakMemoryBytes),
        },
        { key: "pid", label: msg("diagnostics.pid") },
      ]}
    />
  );
}
