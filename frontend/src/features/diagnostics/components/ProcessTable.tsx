"use client";

import { useState } from "react";

import { formatBytes } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { XSquare } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SortableTable } from "@/shared/ui/sortable-table";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { PairedFields } from "@/shared/ui/paired-may";
import type { ProcessInfo } from "../types";

/** The table exports its rows, so the command stays out: it can hold paths and secrets. */
type Row = Omit<ProcessInfo, "canStop"> & { stop: string };

export function ProcessTable({
  processes,
  stopping,
  onStop,
}: {
  processes: ProcessInfo[];
  /** Process ids that close now. */
  stopping: number[];
  onStop: (pid: number) => void;
}) {
  const [asked, setAsked] = useState<ProcessInfo | null>(null);
  const byPid = new Map(processes.map((item) => [item.pid, item]));
  const rows = processes.map(
    ({ canStop: _, ...item }): Row => ({ ...item, stop: "", command: "" }),
  );
  return (
    <>
      <SortableTable<Row>
        rows={rows}
        rowKey={(row) => String(row.pid)}
        exportName="skynet-processes"
        initialSort="cpu"
        initialDir="desc"
        columns={[
          { key: "name", label: msg("diagnostics.name"), className: "font-medium" },
          { key: "cpu", label: msg("diagnostics.cpu"), render: (row) => `${row.cpu.toFixed(1)}%` },
          {
            key: "memoryBytes",
            label: msg("diagnostics.memory"),
            render: (row) => formatBytes(row.memoryBytes),
          },
          { key: "pid", label: msg("diagnostics.pid") },
          {
            key: "stop",
            displayOnly: true,
            label: msg("diagnostics.action"),
            render: ({ pid }) => {
              const item = byPid.get(pid);
              if (!item?.canStop) return null;
              const label = msg("diagnostics.stop_name", { name: item.name });
              const busy = stopping.includes(pid);
              return (
                <PairedFields call="POST /local/engine/v1/diagnostics/stopProcess">
                  <TooltipButton tooltip={label}>
                    <Button
                      size="icon-sm"
                      variant="ghost"
                      aria-label={label}
                      aria-disabled={busy || undefined}
                      onClick={() => !busy && setAsked(item)}
                      className="text-muted-foreground hover:text-foreground"
                    >
                      {busy ? <Spinner now /> : <XSquare aria-hidden="true" />}
                    </Button>
                  </TooltipButton>
                </PairedFields>
              );
            },
          },
          {
            key: "command",
            displayOnly: true,
            label: msg("diagnostics.command"),
            render: ({ pid }) => (
              <bdi
                dir="ltr"
                title={byPid.get(pid)?.command}
                className="block max-w-64 truncate font-mono text-xs text-muted-foreground"
              >
                {byPid.get(pid)?.command}
              </bdi>
            ),
          },
        ]}
      />
      <ConfirmDialog
        open={asked !== null}
        onOpenChange={(open) => !open && setAsked(null)}
        variant="danger"
        title={msg("diagnostics.stop_title", { name: asked?.name ?? "" })}
        description={msg("diagnostics.stop_help")}
        confirmLabel={msg("diagnostics.stop")}
        cancelLabel={msg("diagnostics.cancel")}
        onConfirm={() => {
          if (asked) onStop(asked.pid);
          setAsked(null);
        }}
      />
    </>
  );
}
