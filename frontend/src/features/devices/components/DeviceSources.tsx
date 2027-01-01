"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { DeviceHost, DeviceSource } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import {
  ArrowClockwise,
  Cloud,
  DotsThree,
  HardDrives,
  PencilSimple,
  Plus,
  Terminal,
  Trash,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { TextBone } from "@/shared/ui/skeleton";
import { StatusPill } from "@/shared/ui/status-badge";
import { usePairedMay } from "@/shared/hooks/use-paired-may";

import { deviceActionFailed } from "../hooks/use-devices";
import { newSource } from "../lib/device-sources";
import { DeviceSourceDialog } from "./DeviceSourceDialog";
import { HostDetail } from "./HostDiagnostics";

const KINDS = [
  { kind: "ssh", icon: Terminal },
  { kind: "expo", icon: Cloud },
  { kind: "simlock", icon: HardDrives },
] as const;

function describe(source: DeviceSource): string {
  switch (source.kind) {
    case "ssh":
      return source.port ? `${source.address}:${source.port}` : source.address;
    case "expo":
      return msg("devices.source_expo_limits", {
        count: source.maxDevices,
        max: source.maxMinutes,
        idle: source.idleMinutes,
      });
    case "simlock":
      return msg("devices.source_simlock_limits", {
        address: source.address.replace(/^https?:\/\//, ""),
        count: source.maxDevices,
        max: source.maxMinutes,
      });
  }
}

/** The other places with devices: machines over SSH, the simulators of Expo, and Simlock gateways. */
export function DeviceSources({ hosts }: { hosts: readonly DeviceHost[] }) {
  const [sources, setSources] = React.useState<readonly DeviceSource[] | "failed" | null>(null);
  const [attempt, setAttempt] = React.useState(0);
  const [editing, setEditing] = React.useState<{ source: DeviceSource; isNew: boolean } | null>(null);
  const [removing, setRemoving] = React.useState<DeviceSource | null>(null);
  const [busy, setBusy] = React.useState(false);
  const mayRemove = usePairedMay("POST /local/engine/v1/deviceHosts/remove");
  const mayRetry = usePairedMay("POST /local/engine/v1/deviceHosts/retry");
  const maySave = usePairedMay("POST /local/engine/v1/deviceHosts/save");
  React.useEffect(() => {
    let gone = false;
    engineCall<readonly DeviceSource[]>("deviceHosts", "list").then(
      (list) => !gone && setSources(list),
      () => !gone && setSources("failed"),
    );
    return () => {
      gone = true;
    };
  }, [attempt]);
  const reload = () => setAttempt((count) => count + 1);

  const remove = async () => {
    if (!removing) return;
    setBusy(true);
    try {
      await engineCall<void>("deviceHosts", "remove", removing.id);
      setRemoving(null);
      reload();
    } catch {
      deviceActionFailed();
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="flex flex-col py-3">
      <div className="flex min-h-8 items-center justify-between gap-2">
        <SettingsHeading icon={HardDrives}>{msg("devices.sources")}</SettingsHeading>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="outline" size="sm" disabled={!maySave}>
              <Plus aria-hidden="true" />
              {msg("devices.add_source")}
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            {KINDS.map(({ kind, icon: Icon }) => (
              <DropdownMenuItem key={kind} onSelect={() => setEditing({ source: newSource(kind), isNew: true })}>
                <Icon aria-hidden="true" />
                {msg(`devices.source_kind_${kind}`)}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      <div className="flex flex-col ps-7">
        {sources === null && (
          <p role="status" aria-label={msg("devices.sources_loading")} className="text-xs">
            <TextBone>{msg("devices.sources_empty")}</TextBone>
          </p>
        )}
        {sources === "failed" && (
          <InlineErrorRow
            title={msg("devices.sources_failed")}
            message={msg("devices.failed_hint")}
            action={
              <Button
                variant="outline"
                size="xs"
                onClick={() => {
                  setSources(null);
                  reload();
                }}
              >
                {msg("devices.retry")}
              </Button>
            }
          />
        )}
        {Array.isArray(sources) && sources.length === 0 && (
          <p className="text-xs text-muted-foreground">{msg("devices.sources_empty")}</p>
        )}
        {Array.isArray(sources) &&
          sources.map((source: DeviceSource) => {
            const { status = "off", detail } = hosts.find((host) => host.id === source.id) ?? {};
            return (
              <SettingsRow
                key={source.id}
                label={<bdi>{source.name}</bdi>}
                description={
                  <>
                    <bdi className="break-words">{describe(source)}</bdi>
                    {detail && <HostDetail detail={detail} />}
                  </>
                }
                inline
              >
                {status !== "off" && (
                  <StatusPill tone={status === "ready" ? "success" : status === "failed" ? "failed" : "running"}>
                    {msg(`devices.source_${status}`)}
                  </StatusPill>
                )}
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button
                      variant="ghost"
                      size="icon-xs"
                      aria-label={msg("devices.source_actions", { name: source.name })}
                    >
                      <DotsThree aria-hidden="true" />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    {status === "failed" && (
                      <DropdownMenuItem
                        disabled={!mayRetry}
                        onSelect={() =>
                          void engineCall<void>("deviceHosts", "retry", source.id).catch(deviceActionFailed)
                        }
                      >
                        <ArrowClockwise aria-hidden="true" />
                        {msg("devices.retry")}
                      </DropdownMenuItem>
                    )}
                    <DropdownMenuItem disabled={!maySave} onSelect={() => setEditing({ source, isNew: false })}>
                      <PencilSimple aria-hidden="true" />
                      {msg("devices.source_edit")}
                    </DropdownMenuItem>
                    <DropdownMenuItem disabled={!mayRemove} onSelect={() => setRemoving(source)}>
                      <Trash aria-hidden="true" />
                      {msg("devices.source_remove")}
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </SettingsRow>
            );
          })}
      </div>
      {editing && (
        <DeviceSourceDialog
          key={editing.source.id}
          {...editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            reload();
          }}
        />
      )}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(open) => !open && setRemoving(null)}
        title={msg("devices.source_remove_title", { name: removing?.name ?? "" })}
        description={msg("devices.source_remove_hint")}
        confirmLabel={msg("devices.source_remove")}
        cancelLabel={msg("settings.keys.cancel")}
        onConfirm={() => void remove()}
        variant="danger"
        pending={busy}
      />
    </section>
  );
}
