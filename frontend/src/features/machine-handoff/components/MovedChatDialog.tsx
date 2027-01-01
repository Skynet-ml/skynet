"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Bone } from "@/shared/ui/skeleton";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { useMovedChat, type MovedChat } from "../hooks/use-moved-chat";
import { openPageThere, pageThere, portOf, portProblemText } from "../lib/ports-there";
import { ThereComposer } from "./ThereComposer";
import { ThereServers } from "./ThereServers";

// The chat panel imports this feature, so its message list loads only when the dialog needs it.
const EngineThread = React.lazy(() => import("@/features/agent-panel/engine-thread"));
const EngineRequests = React.lazy(() => import("@/features/agent-panel/engine-requests"));

const problemText = (problem: NonNullable<MovedChat["problem"]>) => msg(`machine_handoff.there.${problem}`);

function Loading() {
  return (
    <div role="status" aria-label={msg("machine_handoff.there.loading")} className="flex flex-col gap-4 px-5 py-6">
      <Bone className="h-9 w-2/5 self-end" />
      <Bone className="h-4 w-11/12" />
      <Bone className="h-4 w-4/5" />
      <Bone className="h-4 w-3/5" />
    </div>
  );
}

/**
 * A chat of another computer, as that computer has it now: one that moved there, or one of its own.
 * A link with full access lets the user answer here. With a lower one it is only to read.
 */
export function MovedChatDialog({
  chatId,
  machine,
  open,
  onOpenChange,
}: {
  chatId: string;
  machine: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { state, problem, retry } = useMovedChat(chatId, open);
  const [reading, setReading] = React.useState(false);
  const loadEarlier = async () => {
    setReading(true);
    try {
      await engineCall<void>("movedChat", "loadEarlier", chatId);
    } catch {
      toast.error(msg("machine_handoff.there.earlier_failed"), { toastId: "machine-handoff" });
    } finally {
      setReading(false);
    }
  };
  const name = state?.computer || machine;
  const canAnswer = usePairedMay("POST /local/engine/v1/movedChat/send") && state?.canAnswer === true;
  const mayOpen = usePairedMay("POST /local/engine/v1/movedChat/openPort");
  // `localhost` in this chat is the other computer. Here the same address can be another page, or nothing.
  const openThere = (event: React.MouseEvent) => {
    const link = event.target instanceof Element ? event.target.closest("a[href]") : null;
    const page = pageThere(link?.getAttribute("href") ?? "");
    if (!page) return;
    event.preventDefault();
    event.stopPropagation();
    if (!mayOpen) {
      toast.error(msg("machine_handoff.there.port_denied"), { toastId: "machine-handoff" });
      return;
    }
    openPageThere(chatId, page).catch((error: unknown) =>
      toast.error(portProblemText(error, name, portOf(page)), { toastId: "machine-handoff" }),
    );
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex h-[min(48rem,88dvh)] w-[min(56rem,94vw)] max-w-[min(56rem,94vw)] flex-col gap-3 sm:max-w-[min(56rem,94vw)]">
        <DialogTitleRow
          title={state?.title.trim() || msg("machine_handoff.there.title")}
          description={msg(state?.working ? "machine_handoff.there.working" : "machine_handoff.there.on", { name })}
        />
        {problem && (
          <InlineErrorRow
            message={problemText(problem)}
            action={<RetryIconButton label={msg("machine_handoff.retry")} onClick={retry} />}
          />
        )}
        {(state || !problem) && (
          <div
            className="flex min-h-0 flex-1 flex-col border-y border-border/60"
            onClickCapture={openThere}
            // The middle button opens a link too, and the browser sends no click for it.
            onAuxClickCapture={(event) => event.button === 1 && openThere(event)}
          >
            {state ? (
              <React.Suspense fallback={<Loading />}>
                <EngineThread
                  messages={state.messages}
                  header={
                    state.hasEarlier && (
                      <Button
                        variant="ghost"
                        size="sm"
                        className="mx-auto flex"
                        disabled={reading}
                        onClick={() => void loadEarlier()}
                      >
                        {msg("machine_handoff.there.earlier")}
                      </Button>
                    )
                  }
                />
              </React.Suspense>
            ) : (
              <Loading />
            )}
          </div>
        )}
        {state?.canAnswer === true && mayOpen && <ThereServers chatId={chatId} name={name} />}
        {state && canAnswer ? (
          <>
            <React.Suspense fallback={null}>
              <EngineRequests chatId={chatId} messages={state.messages} working={state.working} />
            </React.Suspense>
            <ThereComposer chatId={chatId} name={name} state={state} />
          </>
        ) : (
          <p className="text-xs text-pretty text-muted-foreground">{msg("machine_handoff.there.answer", { name })}</p>
        )}
      </DialogContent>
    </Dialog>
  );
}
