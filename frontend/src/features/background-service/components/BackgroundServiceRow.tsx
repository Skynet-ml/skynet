"use client";

import { useState } from "react";

import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ArrowClockwise, HardDrives } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { StatusPill } from "@/shared/ui/status-badge";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import type { BackgroundServiceRowProps, ServiceAction, ServiceState } from "../types";


function Status({ service, busy }: Pick<BackgroundServiceRowProps, "service" | "busy">) {
  if (busy)
    return (
      <span className="flex items-center gap-1.5">
        <Spinner now size="xs" />
        {msg(`background_service.busy_${busy}`)}
      </span>
    );
  switch (service.status) {
    case "running":
      return (
        <>
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <StatusPill tone="success">{msg("background_service.running")}</StatusPill>
            <span>{msg("background_service.version", { version: service.version })}</span>
          </span>
          {service.updateReady && <span className="text-foreground">{msg("background_service.update_ready")}</span>}
        </>
      );
    case "broken":
      return (
        <>
          <StatusPill tone="failed">{msg("background_service.broken")}</StatusPill>
          <span>{msg("background_service.broken_hint")}</span>
          <span>
            {msg("background_service.log")}
            <bdi dir="ltr" className="block font-mono text-start [overflow-wrap:anywhere]">
              {service.logPath}
            </bdi>
          </span>
        </>
      );
    case "unavailable":
      return <span className="text-foreground">{msg(`background_service.${service.reason}`)}</span>;
    default:
      return null;
  }
}

function Control({
  service,
  busy,
  act,
}: {
  service: ServiceState;
  busy: ServiceAction | null;
  act: (action: ServiceAction) => void;
}) {
  if (service.status === "loading") return <Bone className="h-5 w-9 rounded-full" />;
  const installed = service.status === "running" || service.status === "broken";
  return (
    <>
      {service.status === "running" && (
        <TooltipButton tooltip={msg("background_service.restart")}>
          <Button
            variant="ghost"
            size="icon-sm"
            className="-my-1.5 text-muted-foreground hover:text-foreground"
            aria-label={msg("background_service.restart")}
            disabled={busy !== null}
            onClick={() => act("restart")}
          >
            <ArrowClockwise aria-hidden />
          </Button>
        </TooltipButton>
      )}
      <Switch
        checked={busy === "install" || (installed && busy !== "remove")}
        disabled={busy !== null || service.status === "unavailable"}
        aria-label={msg("background_service.label")}
        onCheckedChange={(on) => act(on ? "install" : "remove")}
      />
    </>
  );
}

/** Chats go on after the app closes: on, off, restart and repair of the program that runs them. */
export function BackgroundServiceRow(props: BackgroundServiceRowProps) {
  const { service, busy, workingChats, onAction, onRetry } = props;
  const [asking, setAsking] = useState<"remove" | "restart">("restart");
  const [open, setOpen] = useState(false);
  if (service.status === "failed")
    return (
      <InlineErrorRow
        className="my-3 items-center"
        message={msg("background_service.failed")}
        action={<RetryIconButton label={msg("background_service.retry")} onClick={onRetry} />}
      />
    );
  const act = (action: ServiceAction) => {
    if (workingChats > 0 && (action === "remove" || action === "restart")) {
      setAsking(action);
      setOpen(true);
    } else onAction(action);
  };
  return (
    <>
      <SettingsRow
        inline
        icon={HardDrives}
        label={msg("background_service.label")}
        description={
          <span className="flex flex-col items-start gap-1.5">
            {msg("background_service.description")}
            <span role="status" className="flex flex-col items-start gap-1.5 empty:hidden">
              <Status service={service} busy={busy} />
            </span>
            {service.status === "broken" && !busy && (
              <Button size="sm" variant="outline" onClick={() => act("repair")}>
                {msg("background_service.repair")}
              </Button>
            )}
          </span>
        }
      >
        <Control service={service} busy={busy} act={act} />
      </SettingsRow>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={msg(`background_service.${asking}_title`)}
        description={msg(`background_service.${asking}_text`, { count: workingChats })}
        confirmLabel={msg(asking === "remove" ? "background_service.remove_confirm" : "background_service.restart")}
        cancelLabel={msg("background_service.cancel")}
        variant="danger"
        onConfirm={() => {
          setOpen(false);
          onAction(asking);
        }}
      />
    </>
  );
}
