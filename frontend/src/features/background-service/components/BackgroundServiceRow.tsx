"use client";

import { useState } from "react";

import { screenText } from "@/shared/lib/screen-texts";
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

const text = screenText("background_service");

function Status({ service, busy }: Pick<BackgroundServiceRowProps, "service" | "busy">) {
  if (busy)
    return (
      <span className="flex items-center gap-1.5">
        <Spinner now size="xs" />
        {text(`busy_${busy}`)}
      </span>
    );
  switch (service.status) {
    case "running":
      return (
        <>
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <StatusPill tone="success">{text("running")}</StatusPill>
            <span>{text("version", { version: service.version })}</span>
          </span>
          {service.updateReady && <span className="text-foreground">{text("update_ready")}</span>}
        </>
      );
    case "broken":
      return (
        <>
          <StatusPill tone="failed">{text("broken")}</StatusPill>
          <span>{text("broken_hint")}</span>
          <span>
            {text("log")}
            <bdi dir="ltr" className="block font-mono text-start [overflow-wrap:anywhere]">
              {service.logPath}
            </bdi>
          </span>
        </>
      );
    case "unavailable":
      return <span className="text-foreground">{text(service.reason)}</span>;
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
        <TooltipButton tooltip={text("restart")}>
          <Button
            variant="ghost"
            size="icon-sm"
            className="-my-1.5 text-muted-foreground hover:text-foreground"
            aria-label={text("restart")}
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
        aria-label={text("label")}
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
        message={text("failed")}
        action={<RetryIconButton label={text("retry")} onClick={onRetry} />}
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
        label={text("label")}
        description={
          <span className="flex flex-col items-start gap-1.5">
            {text("description")}
            <span role="status" className="flex flex-col items-start gap-1.5 empty:hidden">
              <Status service={service} busy={busy} />
            </span>
            {service.status === "broken" && !busy && (
              <Button size="sm" variant="outline" onClick={() => act("repair")}>
                {text("repair")}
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
        title={text(`${asking}_title`)}
        description={text(`${asking}_text`, { count: workingChats })}
        confirmLabel={text(asking === "remove" ? "remove_confirm" : "restart")}
        cancelLabel={text("cancel")}
        variant="danger"
        onConfirm={() => {
          setOpen(false);
          onAction(asking);
        }}
      />
    </>
  );
}
