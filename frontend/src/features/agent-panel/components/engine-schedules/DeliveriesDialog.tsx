"use client";

import * as React from "react";

import type {
  ScheduledTaskInfo,
  WebhookDeliveryDetail,
  WebhookDeliveryInfo,
  WebhookDeliveryOutcome,
} from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { ArrowLeft, ArrowsClockwise } from "@/shared/ui/icons";
import { Badge } from "@/shared/ui/primitives/badge";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { formatWhen } from "@/shared/ui/schedule/schedule-editor";
import { ScheduleLoadError } from "@/shared/ui/schedule/schedule-parts";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone } from "@/shared/ui/skeleton";

import { useScheduleCalls } from "../../lib/schedule-computer";

const BAD: readonly WebhookDeliveryOutcome[] = ["dispatch_failed", "rejected_signature"];

function Outcome({ delivery }: { delivery: WebhookDeliveryInfo }) {
  const text = msg(
    delivery.outcome === "accepted" && delivery.waits
      ? "engine_schedule.delivery.waits"
      : `engine_schedule.delivery.${delivery.outcome}`,
  );
  return (
    <Badge
      size="sm"
      variant={
        BAD.includes(delivery.outcome) ? "destructive" : delivery.outcome === "accepted" ? "secondary" : "outline"
      }
    >
      {text}
    </Badge>
  );
}

/** Reads one thing for the dialog. A new `read` starts again and drops the old answer. */
function useRead<T>(read: () => Promise<T>) {
  const [state, setState] = React.useState<{ read: unknown; value: T | null; error?: unknown }>();
  const [turn, setTurn] = React.useState(0);
  React.useEffect(() => {
    let live = true;
    read().then(
      (value) => live && setState({ read, value }),
      (error: unknown) => live && setState({ read, value: null, error: error ?? true }),
    );
    return () => {
      live = false;
    };
  }, [read, turn]);
  const mine = state?.read === read ? state : null;
  return {
    value: mine?.value ?? null,
    error: mine?.error,
    reload: () => {
      setState((now) => (now?.error ? undefined : now));
      setTurn((now) => now + 1);
    },
  };
}

const Loading = () => (
  <SkeletonStatus>
    <div className="space-y-2 py-2">
      <Bone className="h-6 w-full" />
      <Bone className="h-6 w-full" />
    </div>
  </SkeletonStatus>
);

function Block({ label, children }: { label: string; children: string }) {
  return (
    <section className="space-y-1">
      <h4 className="text-xs text-muted-foreground">{label}</h4>
      <pre dir="ltr" className="max-h-48 overflow-auto bg-muted/50 p-2 text-start text-xs break-words whitespace-pre-wrap">
        {children}
      </pre>
    </section>
  );
}

function Detail({ taskId, deliveryId }: { taskId: string; deliveryId: string }) {
  const { call, failure } = useScheduleCalls();
  const read = React.useCallback(
    () => call<WebhookDeliveryDetail>("delivery", taskId, deliveryId),
    [call, taskId, deliveryId],
  );
  const { value, error, reload } = useRead(read);
  if (error) return <ScheduleLoadError text={failure(error, msg("engine_schedule.delivery.load_failed"))} onRetry={reload} />;
  if (!value) return <Loading />;
  const headers = Object.entries(value.headers);
  return (
    <div className="max-h-[60vh] space-y-3 overflow-y-auto edge-fade-y text-sm">
      <p className="flex flex-wrap items-center gap-2">
        <Outcome delivery={value} />
        <span className="text-muted-foreground">
          <bdi dir="ltr">{value.method}</bdi> · {formatWhen(value.receivedAt)}
        </span>
        {value.signatureVerified && (
          <span className="text-muted-foreground">{msg("engine_schedule.delivery.verified")}</span>
        )}
      </p>
      {value.error && (
        <p dir="auto" className="text-xs text-destructive">
          {value.error}
        </p>
      )}
      {value.prompt ? (
        <Block label={msg("engine_schedule.delivery.prompt")}>{value.prompt}</Block>
      ) : (
        <p className="text-xs text-muted-foreground">
          {msg(value.waits ? "engine_schedule.delivery.later" : "engine_schedule.delivery.no_run")}
        </p>
      )}
      {value.missingFields.length > 0 && (
        <Block label={msg("engine_schedule.delivery.empty_fields", { count: value.missingFields.length })}>
          {value.missingFields.join("\n")}
        </Block>
      )}
      {headers.length > 0 && (
        <Block label={msg("engine_schedule.delivery.headers")}>
          {headers.map(([name, text]) => `${name}: ${text}`).join("\n")}
        </Block>
      )}
      {value.query && <Block label={msg("engine_schedule.delivery.query")}>{value.query}</Block>}
      {value.body ? (
        <Block
          label={msg(value.bodyTruncated ? "engine_schedule.delivery.body_cut" : "engine_schedule.delivery.body")}
        >
          {value.body}
        </Block>
      ) : (
        <p className="text-xs text-muted-foreground">{msg("engine_schedule.delivery.no_body")}</p>
      )}
    </div>
  );
}

/** The requests that a webhook task got, and what each one did. */
export function DeliveriesDialog({ task, onClose }: { task: ScheduledTaskInfo; onClose: () => void }) {
  const [shown, setShown] = React.useState<string | null>(null);
  const { call, failure } = useScheduleCalls();
  const read = React.useCallback(
    () => call<readonly WebhookDeliveryInfo[]>("deliveries", task.id),
    [call, task.id],
  );
  const { value, error, reload } = useRead(read);
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-xl">
        <DialogTitleRow
          title={msg("engine_schedule.deliveries")}
          description={<bdi>{task.title}</bdi>}
        />
        {shown ? (
          <>
            <Button type="button" variant="ghost" size="xs" className="self-start" onClick={() => setShown(null)}>
              <ArrowLeft className="rtl:-scale-x-100" aria-hidden />
              {msg("artifacts.back")}
            </Button>
            <Detail taskId={task.id} deliveryId={shown} />
          </>
        ) : (
          <>
            <Button type="button" variant="ghost" size="xs" className="self-start" onClick={reload}>
              <ArrowsClockwise aria-hidden />
              {msg("engine_schedule.delivery.refresh")}
            </Button>
            {error ? (
              <ScheduleLoadError text={failure(error, msg("engine_schedule.delivery.load_failed"))} onRetry={reload} />
            ) : !value ? (
              <Loading />
            ) : value.length === 0 ? (
              <p className="py-6 text-center text-sm text-muted-foreground">{msg("engine_schedule.delivery.none")}</p>
            ) : (
              <ul className="max-h-[60vh] divide-y divide-border/60 overflow-y-auto edge-fade-y">
                {value.map((delivery) => (
                  <li key={delivery.id}>
                    <button
                      type="button"
                      className="flex w-full flex-wrap items-center gap-2 px-1 py-2 text-start text-sm hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                      onClick={() => setShown(delivery.id)}
                    >
                      <Outcome delivery={delivery} />
                      <bdi dir="ltr" className="text-xs">
                        {delivery.method}
                      </bdi>
                      <span className="text-xs text-muted-foreground">{formatWhen(delivery.receivedAt)}</span>
                      {delivery.missingFields.length > 0 && (
                        <span className="text-xs text-muted-foreground">
                          {msg("engine_schedule.delivery.empty_fields", { count: delivery.missingFields.length })}
                        </span>
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
