"use client";

import { useState } from "react";

import { EngineError, engineCall } from "@/features/local-engine";
import type { TraceServer, TraceServerCheck, TraceSignal } from "@/features/local-engine/types";
import { EngineLoadFailed, useEngineSetting } from "@/features/settings";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { ChartBar, ListBullets, Pulse, ShareNetwork } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { Spinner } from "@/shared/ui/spinner";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { PairedFields } from "@/shared/ui/paired-may";

const SIGNALS: TraceSignal[] = ["traces", "metrics", "logs"];
const ICONS = { traces: Pulse, metrics: ChartBar, logs: ListBullets };
type Check = TraceServerCheck | { state: "checking" | "failed" };

const isAddress = (url: string) => /^https?:\/\/\S+$/i.test(url) && URL.canParse(url);

function stateText(url: string, saved: string, check: Check | undefined): string {
  if (!url) return msg("trace_server.off");
  if (!check) return msg(url === saved ? "trace_server.not_checked" : "trace_server.not_saved");
  switch (check.state) {
    case "connected":
      return msg("trace_server.connected", { count: check.milliseconds });
    case "rejected":
      return msg("trace_server.rejected", { status: check.status });
    default:
      return msg(`trace_server.${check.state}`);
  }
}

/** The user's own OpenTelemetry server. With no address, nothing leaves the computer. */
export function TraceServerSettings() {
  const { shown, value, failed, refreshing, reload, change } = useEngineSetting<TraceServer>("traceServer", "read");
  const [drafts, setDrafts] = useState<Partial<Record<TraceSignal, string>>>({});
  const [checks, setChecks] = useState<Partial<Record<TraceSignal, { url: string; check: Check }>>>({});
  const [saving, setSaving] = useState(false);
  if (!shown) return null;

  const urlOf = (signal: TraceSignal) => (drafts[signal] ?? value?.saved[signal] ?? "").trim();
  const changed = value ? SIGNALS.filter((signal) => urlOf(signal) !== value.saved[signal]) : [];
  const wrong = SIGNALS.filter((signal) => urlOf(signal) !== "" && !isAddress(urlOf(signal)));
  const needsRestart = value !== null && SIGNALS.some((signal) => value.saved[signal] !== value.running[signal]);

  const test = async (signal: TraceSignal) => {
    const url = urlOf(signal);
    const show = (check: Check) => setChecks((all) => ({ ...all, [signal]: { url, check } }));
    show({ state: "checking" });
    try {
      show(await engineCall<TraceServerCheck>("traceServer", "check", signal, url));
    } catch (error) {
      if (!(error instanceof EngineError)) throw error;
      show({ state: "failed" });
    }
  };
  const save = async () => {
    if (!value) return;
    const next = Object.fromEntries(changed.map((signal) => [signal, urlOf(signal)]));
    setSaving(true);
    const done = await change({ ...value, saved: { ...value.saved, ...next } }, () =>
      engineCall<TraceServer>("traceServer", "save", next),
    );
    if (done) setDrafts({});
    setSaving(false);
  };

  return (
    <section aria-labelledby="trace-server-title">
      <SettingsHeading id="trace-server-title" icon={ShareNetwork}>
        {msg("trace_server.title")}
      </SettingsHeading>
      <p className="mt-1 text-sm text-pretty text-muted-foreground">{msg("trace_server.about")}</p>
      {failed && <EngineLoadFailed busy={refreshing} onRetry={() => void reload()} />}
      {!failed &&
        SIGNALS.map((signal) => {
          const url = urlOf(signal);
          const invalid = wrong.includes(signal);
          const last = checks[signal]?.url === url ? checks[signal].check : undefined;
          const bad = invalid || ["rejected", "timed_out", "unreachable", "failed"].includes(last?.state ?? "");
          const label = msg(`trace_server.${signal}`);
          return (
            <SettingsRow
              key={signal}
              icon={ICONS[signal]}
              label={label}
              description={
                <span id={`trace-${signal}`} role="status" className={cn("tabular-nums", bad && "text-destructive")}>
                  {value && (invalid ? msg("trace_server.wrong") : stateText(url, value.saved[signal], last))}
                </span>
              }
            >
              <PairedFields call="POST /local/engine/v1/traceServer/save">
                <Input
                  dir="ltr"
                  type="text"
                  inputMode="url"
                  value={drafts[signal] ?? value?.saved[signal] ?? ""}
                  placeholder={`http://localhost:4318/v1/${signal}`}
                  disabled={!value || saving}
                  aria-label={label}
                  aria-invalid={invalid || undefined}
                  aria-describedby={`trace-${signal}`}
                  autoComplete="off"
                  autoCapitalize="none"
                  spellCheck={false}
                  className={cn(TOUCH_FIELD_SM, "w-full sm:w-64")}
                  onChange={(event) => setDrafts((all) => ({ ...all, [signal]: event.target.value }))}
                />
              </PairedFields>
              <PairedFields call="POST /local/engine/v1/traceServer/check">
                <Button
                  size="sm"
                  variant="outline"
                  aria-label={msg("trace_server.test_name", { name: label })}
                  disabled={!url || invalid || saving || last?.state === "checking"}
                  onClick={() => void test(signal)}
                >
                  {last?.state === "checking" && <Spinner now />}
                  {msg("trace_server.test")}
                </Button>
              </PairedFields>
            </SettingsRow>
          );
        })}
      <PairedFields call="POST /local/engine/v1/traceServer/save">
        {changed.length > 0 && (
          <div className="flex justify-end gap-2 pt-3">
            <Button size="sm" variant="ghost" disabled={saving} onClick={() => setDrafts({})}>
              {msg("trace_server.discard")}
            </Button>
            <Button size="sm" disabled={saving || wrong.length > 0} onClick={() => void save()}>
              {saving && <Spinner now />}
              {msg("trace_server.save")}
            </Button>
          </div>
        )}
      </PairedFields>
      {needsRestart && !saving && (
        <p role="status" className="pt-3 text-xs text-muted-foreground">
          {msg("trace_server.restart")}
        </p>
      )}
    </section>
  );
}
