"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { Shield } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";

import { confirmArtifactSetup } from "../lib/api";
import type { ArtifactSetup, SetupReport } from "../lib/types";
import { libraryErrorText } from "./LibraryList";

/** The report's lines, in the order a reader checks them. */
export function setupLines(report: SetupReport): string[] {
  const lines: string[] = [];
  if (report.dynamic) lines.push(msg("artifacts.setup.dynamic"));
  if (report.reads_data) lines.push(msg("artifacts.setup.reads_data"));
  if (report.writes_data) lines.push(msg("artifacts.setup.writes_data"));
  if (report.columns.length > 0)
    lines.push(formatMsg("artifacts.setup.columns", { columns: report.columns.join(", ") }));
  if (report.storage) lines.push(msg("artifacts.setup.storage"));
  if (report.model_calls) lines.push(msg("artifacts.setup.model_calls"));
  if (report.jobs) lines.push(msg("artifacts.setup.jobs"));
  if (report.network) lines.push(msg("artifacts.setup.network"));
  if (report.connectors.length > 0)
    lines.push(formatMsg("artifacts.setup.connectors", { connectors: report.connectors.join(", ") }));
  if (lines.length === 0) lines.push(msg("artifacts.setup.nothing"));
  return lines;
}

/**
 * The setup stage of a shared UI (SKY-1057). It shows before the first
 * render: what the code does, a network switch that starts off, and a note
 * that the UI uses the receiver's own connectors and budget. The UI renders
 * only after the receiver confirms.
 */
export function SetupStage({ setup, onConfirmed }: { setup: ArtifactSetup; onConfirmed: () => void }) {
  const [network, setNetwork] = React.useState(false);
  const [pending, setPending] = React.useState(false);
  const [status, setStatus] = React.useState<string | null>(null);
  const confirm = async () => {
    setPending(true);
    setStatus(null);
    try {
      await confirmArtifactSetup(setup.artifact_id, network);
      onConfirmed();
    } catch (error) {
      setStatus(libraryErrorText(error));
    } finally {
      setPending(false);
    }
  };
  return (
    <section
      aria-label={msg("artifacts.setup.title")}
      className="flex h-full flex-col gap-3 overflow-y-auto p-4 text-sm"
    >
      <h3 className="flex items-center gap-2 text-sm! font-medium! text-foreground">
        <Shield className="size-4 shrink-0" aria-hidden />
        {msg("artifacts.setup.title")}
      </h3>
      <p className="text-muted-foreground">{msg("artifacts.setup.intro")}</p>
      <ul className="flex list-disc flex-col gap-1 ps-5 text-foreground">
        {setupLines(setup.report).map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
      <p className="text-xs text-muted-foreground">{msg("artifacts.setup.scan_note")}</p>
      <p className="text-muted-foreground">{msg("artifacts.setup.own_account")}</p>
      <label className="flex items-center gap-2 text-foreground">
        <Switch checked={network} onCheckedChange={setNetwork} />
        {msg("artifacts.setup.network_switch")}
      </label>
      <div>
        <Button size="xs" disabled={pending} onClick={() => void confirm()}>
          {msg("artifacts.setup.confirm")}
        </Button>
      </div>
      {status && (
        <p role="status" className="text-xs text-destructive">
          {status}
        </p>
      )}
    </section>
  );
}
