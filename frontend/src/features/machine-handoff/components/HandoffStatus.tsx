"use client";

import { msg } from "@/shared/lib/messages";
import type { ReactNode } from "react";

import { useWait } from "@/shared/hooks/use-wait";
import { ArrowRight, CheckCircle, Clock, WarningCircle } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Spinner } from "@/shared/ui/spinner";
import { WaitProgress } from "@/shared/ui/wait-progress";
import type { Handoff } from "../types";

/** The first move takes about this long, until this computer has its own times. */
const FIRST_MOVE_MS = 30_000;

/**
 * The move of the open chat, above its message box. While the chat moves and after it moved, the
 * app shows this and no message box: `phase` is then "moving" or "moved".
 */
export function HandoffStatus({
  handoff,
  onKeepHere,
  onOpenThere,
  onRetry,
  onDismiss,
}: {
  handoff: Handoff;
  /** Left out while the organization allows no linked computers, as is `onRetry`. */
  onKeepHere?: () => void;
  /** Left out while this app cannot open a chat on the other computer. */
  onOpenThere?: () => void;
  onRetry?: () => void;
  /** Closes the message of a failed move. */
  /** Left out without the permission to cancel the move. */
  onDismiss?: () => void;
}) {
  const { phase, machine } = handoff;
  const values = { name: machine };
  if (phase === "moving")
    return <Moving machine={machine} startedAt={handoff.startedAt} measured={handoff.measured} />;
  if (phase === "waiting")
    return (
      <Row
        icon={<Clock className="size-4 text-muted-foreground" aria-hidden="true" />}
        title={msg("machine_handoff.waiting", values)}
        detail={msg("machine_handoff.waiting_hint")}
      >
        <Button variant="outline" size="sm" disabled={!onKeepHere} onClick={onKeepHere}>
          {msg("machine_handoff.keep_here")}
        </Button>
      </Row>
    );
  if (phase === "moved")
    return (
      <Row
        icon={<CheckCircle className="size-4 text-[var(--success)]" aria-hidden="true" />}
        title={msg("machine_handoff.moved", values)}
        detail={msg("machine_handoff.moved_hint")}
      >
        {onOpenThere && (
          <Button size="sm" onClick={onOpenThere}>
            {msg("machine_handoff.open_there")}
            <ArrowRight className="size-3.5 rtl:-scale-x-100" aria-hidden="true" />
          </Button>
        )}
      </Row>
    );
  return (
    <Row
      alert
      icon={<WarningCircle className="size-4 text-[var(--danger)]" aria-hidden="true" />}
      title={msg("machine_handoff.failed", values)}
      detail={msg("machine_handoff.failed_hint", { reason: handoff.reason })}
    >
      <Button variant="ghost" size="sm" disabled={!onDismiss} onClick={onDismiss}>
        {msg("machine_handoff.stay")}
      </Button>
      {onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry}>
          {msg("machine_handoff.retry")}
        </Button>
      )}
    </Row>
  );
}

function Moving({
  machine,
  startedAt,
  measured,
}: {
  machine: string;
  startedAt: number;
  measured?: { done: number; total: number };
}) {
  const wait = useWait({
    key: "chat-handoff",
    active: true,
    startedAt,
    measured,
    typicalMs: FIRST_MOVE_MS,
  });
  const title = msg("machine_handoff.moving", { name: machine });
  if (!wait)
    return (
      <Row icon={<Spinner now className="size-4" />} title={title} detail={msg("machine_handoff.moving_hint")} />
    );
  return (
    <div role="status" className="flex flex-col gap-2 border-t border-border/60 px-4 py-3">
      <WaitProgress wait={wait} label={title} className="max-w-none" />
      <p className="text-xs text-muted-foreground">{msg("machine_handoff.moving_hint")}</p>
    </div>
  );
}

export function Row({
  icon,
  title,
  detail,
  alert = false,
  children,
}: {
  icon: ReactNode;
  title: string;
  detail: string;
  alert?: boolean;
  children?: ReactNode;
}) {
  return (
    <div
      role={alert ? "alert" : "status"}
      className="flex flex-wrap items-center gap-x-4 gap-y-3 border-t border-border/60 px-4 py-3"
    >
      <span className="flex min-w-56 flex-1 items-start gap-3">
        <span className="mt-0.5 shrink-0">{icon}</span>
        <span className="flex min-w-0 flex-col gap-0.5">
          <span className="text-sm font-medium [overflow-wrap:anywhere]">{title}</span>
          <span className="text-xs text-pretty text-muted-foreground">{detail}</span>
        </span>
      </span>
      {children && <span className="ms-auto flex shrink-0 items-center gap-2">{children}</span>}
    </div>
  );
}
