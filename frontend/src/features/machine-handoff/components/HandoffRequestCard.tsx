"use client";

import * as React from "react";

import { ConnectDialog } from "@/features/computer-links/connect";
import { EngineError, engineCall } from "@/features/local-engine";
import type { ChatStreamEvents } from "@/features/local-engine/chat-stream";
import type { HandoffOptions } from "@/features/local-engine/types";
import { ManagedNote, useManagedPolicy } from "@/features/managed-policy";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { Desktop } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Bone } from "@/shared/ui/skeleton";
import { idOf, toMachine } from "../lib/machines";
import { isFailure, failureText } from "../text";
import { Machines } from "./MoveChatDialog";

type Request = ChatStreamEvents["agent_request"];
type Load = HandoffOptions | "loading" | "failed";

/** What became of the request, as one line. */
function outcome({ status, answerable, name, label }: Request): string {
  const computer = name ?? label;
  if (status === "accepted")
    return computer
      ? msg("machine_handoff.request.accepted", { name: computer })
      : msg("machine_handoff.request.accepted_plain");
  if (status === "declined") return msg("machine_handoff.request.declined");
  if (status === "pending" && !answerable) return msg("machine_handoff.request.elsewhere");
  return msg("machine_handoff.request.ended");
}

/** The buttons of an open request, and why none of them works when the organization allows no linked computers. */
function Answers({ children }: { children: (denied: boolean) => React.ReactNode }) {
  const policy = useManagedPolicy("limits.linkedEnvironments");
  return (
    <>
      {policy && (
        <ManagedNote
          policy={policy}
          text={msg("managed_policy.linked_computers", { organization: policy.organization })}
        />
      )}
      <div className="flex flex-wrap items-center justify-end gap-2">{children(policy !== null)}</div>
    </>
  );
}

/** The agent asks to move its chat to another computer. The user chooses the computer, or says no. */
export function HandoffRequestCard({ request: given }: { request: Request }) {
  const [answered, setAnswered] = React.useState<Request | null>(null);
  // The chat sends the newer state itself, for example after another window answered.
  const request = given.status === "pending" && answered?.id === given.id ? answered : given;
  const { id, chat_id: chatId, reason, environment_id: wanted, project_id: wantedProject } = request;
  const open = request.status === "pending" && request.answerable;
  const [options, setOptions] = React.useState<Load>("loading");
  const [picked, setPicked] = React.useState<string | null>(null);
  const [sending, setSending] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [attempt, setAttempt] = React.useState(0);
  const mayList = usePairedMay("POST /local/engine/v1/handoff/options");
  const mayMove = usePairedMay("POST /local/engine/v1/handoff/start");
  const mayDecline = usePairedMay("POST /local/engine/v1/requests/declineHandoff");
  const mayConnect = usePairedMay("POST /local/engine/v1/computerLinks/connect");

  /** Shows a request that the engine no longer keeps open. An answer that was given here meanwhile is the newer one. */
  const noteClosed = (read: Request | null) => {
    if (read && (read.status !== "pending" || !read.answerable))
      setAnswered((now) => (now?.id === read.id ? now : read));
  };

  // The chat keeps the request as it was after its turn ended, so a card that mounts later asks the engine.
  const asks = given.status === "pending";
  React.useEffect(() => {
    if (!asks) return;
    let current = true;
    engineCall<Request | null>("requests", "read", chatId, id).then(
      (read) => current && noteClosed(read),
      // The card stays open. The engine refuses an answer that comes too late.
      () => {},
    );
    return () => {
      current = false;
    };
  }, [asks, chatId, id]);

  React.useEffect(() => {
    if (!open || !mayList) return;
    let current = true;
    setOptions("loading");
    engineCall<HandoffOptions>("handoff", "options", chatId).then(
      (read) => current && setOptions(read),
      () => current && setOptions("failed"),
    );
    return () => {
      current = false;
    };
  }, [open, chatId, attempt, mayList]);

  const computers = typeof options === "string" ? [] : options.computers;
  const suggested = computers.find(
    ({ environmentId, projectId, block }) =>
      block === null && environmentId === wanted && (!wantedProject || projectId === wantedProject),
  );
  const chosen =
    computers.find((computer) => computer.block === null && idOf(computer) === picked) ?? suggested ?? null;

  const answer = async (send: () => Promise<Request>) => {
    setSending(true);
    setError(null);
    try {
      setAnswered(await send());
    } catch (failure) {
      const why = failure instanceof EngineError ? failure.reason : undefined;
      setError(isFailure(why) ? failureText(why) : msg("machine_handoff.action_failed"));
      // Another window can have the answer, or the turn was removed. Then the card shows that.
      try {
        noteClosed(await engineCall<Request | null>("requests", "read", chatId, id));
      } catch {
        // The card keeps the error of the answer.
      }
    } finally {
      setSending(false);
    }
  };
  const move = () =>
    chosen &&
    void answer(async () => {
      await engineCall<void>("handoff", "start", chatId, chosen.environmentId, chosen.projectId, id);
      return { ...request, status: "accepted", name: chosen.name };
    });

  return (
    <section
      aria-label={msg("machine_handoff.request.title")}
      className="flex min-w-0 flex-col gap-3 border border-border/60 px-4 py-3"
    >
      <div className="flex items-start gap-3">
        <Desktop className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
        <div className="flex min-w-0 flex-col gap-0.5">
          <p className="text-sm font-medium">{msg("machine_handoff.request.title")}</p>
          {reason && (
            <p dir="auto" className="text-xs text-pretty text-muted-foreground [overflow-wrap:anywhere]">
              {reason}
            </p>
          )}
          {!open && (
            <p role="status" className="text-xs text-muted-foreground">
              {outcome(request)}
            </p>
          )}
        </div>
      </div>
      {open && (
        <>
          {!mayList ? null : options === "loading" ? (
            <div role="status" aria-label={msg("machine_handoff.loading")}>
              <Bone className="h-11 w-full" />
            </div>
          ) : options === "failed" ? (
            <InlineErrorRow
              title={msg("machine_handoff.list_failed")}
              message={msg("machine_handoff.list_failed_hint")}
              action={
                <RetryIconButton
                  label={msg("machine_handoff.retry")}
                  onClick={() => setAttempt((count) => count + 1)}
                />
              }
            />
          ) : computers.length > 0 ? (
            <Machines
              machines={computers.map(toMachine)}
              chosen={chosen && idOf(chosen)}
              onChoose={setPicked}
            />
          ) : (
            <p className="text-xs text-pretty text-muted-foreground">{msg("machine_handoff.request.none_linked")}</p>
          )}
          {error && <InlineErrorRow message={error} />}
          <Answers>
            {(denied) => (
              <>
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={sending || denied || !mayDecline}
                  onClick={() => void answer(() => engineCall<Request>("requests", "declineHandoff", chatId, id))}
                >
                  {msg("machine_handoff.request.no")}
                </Button>
                {typeof options !== "string" && !denied && mayConnect && (
                  <ConnectDialog onConnected={() => setAttempt((count) => count + 1)} />
                )}
                {(typeof options === "string" || computers.length > 0) && (
                  <Button size="sm" disabled={sending || denied || !mayMove || !chosen} onClick={move}>
                    {msg("machine_handoff.move")}
                  </Button>
                )}
              </>
            )}
          </Answers>
        </>
      )}
    </section>
  );
}
