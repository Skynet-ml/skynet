"use client";

import type { ReactNode } from "react";

import { useWait } from "@/shared/hooks/use-wait";
import { ArrowRight, CheckCircle, Clock, WarningCircle } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Spinner } from "@/shared/ui/spinner";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { text } from "../text";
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
  onKeepHere: () => void;
  onOpenThere: () => void;
  onRetry: () => void;
  /** Closes the message of a failed move. */
  onDismiss: () => void;
}) {
  const { phase, machine } = handoff;
  const values = { name: machine };
  if (phase === "moving")
    return <Moving machine={machine} startedAt={handoff.startedAt} measured={handoff.measured} />;
  if (phase === "waiting")
    return (
      <Row
        icon={<Clock className="size-4 text-muted-foreground" aria-hidden="true" />}
        title={text("waiting", values)}
        detail={text("waiting_hint")}
      >
        <Button variant="outline" size="sm" onClick={onKeepHere}>
          {text("keep_here")}
        </Button>
      </Row>
    );
  if (phase === "moved")
    return (
      <Row
        icon={<CheckCircle className="size-4 text-[var(--success)]" aria-hidden="true" />}
        title={text("moved", values)}
        detail={text("moved_hint")}
      >
        <Button size="sm" onClick={onOpenThere}>
          {text("open_there")}
          <ArrowRight className="size-3.5 rtl:-scale-x-100" aria-hidden="true" />
        </Button>
      </Row>
    );
  return (
    <Row
      alert
      icon={<WarningCircle className="size-4 text-[var(--danger)]" aria-hidden="true" />}
      title={text("failed", values)}
      detail={text("failed_hint", { reason: handoff.reason })}
    >
      <Button variant="ghost" size="sm" onClick={onDismiss}>
        {text("stay")}
      </Button>
      <Button variant="outline" size="sm" onClick={onRetry}>
        {text("retry")}
      </Button>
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
  const title = text("moving", { name: machine });
  if (!wait)
    return (
      <Row icon={<Spinner now className="size-4" />} title={title} detail={text("moving_hint")} />
    );
  return (
    <div role="status" className="flex flex-col gap-2 border-t border-border/60 px-4 py-3">
      <WaitProgress wait={wait} label={title} className="max-w-none" />
      <p className="text-xs text-muted-foreground">{text("moving_hint")}</p>
    </div>
  );
}

function Row({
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
