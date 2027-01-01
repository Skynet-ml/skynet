"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import { knownEngineChat, useChatFamily } from "@/features/local-engine/chats";
import type { NativeChild } from "@/features/local-engine/types";
import { providerOfEngineAccount } from "@/features/local-runtime";
import { msg } from "@/shared/lib/messages";
import { AGENT_STOP_CLASS } from "@/shared/ui/agent/agent-chat-frame";
import { TreeStructure } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/primitives/dialog";
import { TooltipButton } from "@/shared/ui/tooltip-button";

/** "RUN_COMMAND" as "Run command". The words are the CLI's own log, as T3 shows them. */
function words(type: string): string {
  const text = type.toLowerCase().replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** The button for the subagent of one call. Only Antigravity keeps a log of the subagents that it runs. */
export function NativeWorkOfCall({ chatKey, callId }: { chatKey: string | null; callId: string }) {
  const { family } = useChatFamily(chatKey);
  const agent = family?.members.find((m) => m.relation === "subagent" && m.cardId === callId);
  const account = chatKey ? knownEngineChat(chatKey)?.model?.account : undefined;
  if (!agent || !account || providerOfEngineAccount(account) !== "antigravity") return null;
  return <NativeWorkButton chatId={agent.chatId} />;
}

/** What the subagents did that the CLI started in one call. It reads their log only while it is open. */
function NativeWorkButton({ chatId }: { chatId: string }) {
  const [open, setOpen] = React.useState(false);
  const label = msg("agent.native_work.title");
  return (
    <>
      <TooltipButton tooltip={label}>
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          aria-label={label}
          onClick={() => setOpen(true)}
          className={AGENT_STOP_CLASS}
        >
          <TreeStructure className="size-3.5" aria-hidden="true" />
        </Button>
      </TooltipButton>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-[min(42rem,92vw)]">
          <DialogHeader>
            <DialogTitle>{label}</DialogTitle>
            <DialogDescription>{msg("agent.native_work.hint")}</DialogDescription>
          </DialogHeader>
          <NativeWork chatId={chatId} />
        </DialogContent>
      </Dialog>
    </>
  );
}

function NativeWork({ chatId }: { chatId: string }) {
  const [work, setWork] = React.useState<readonly NativeChild[] | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const newest = React.useRef(0);
  const read = React.useCallback(async () => {
    const turn = ++newest.current;
    setBusy(true);
    try {
      const next = await engineCall<readonly NativeChild[]>("threads", "nativeWork", chatId);
      if (turn !== newest.current) return;
      setWork(next);
      setFailed(false);
    } catch {
      if (turn === newest.current) setFailed(true);
    }
    if (turn === newest.current) setBusy(false);
  }, [chatId]);
  React.useEffect(() => {
    void read();
    return () => void newest.current++;
  }, [read]);
  return (
    <>
      <div data-native-work className="flex min-w-0 flex-col gap-5 text-sm" aria-busy={busy}>
        {failed ? (
          <p role="alert" className="text-destructive">
            {msg("agent.native_work.failed")}
          </p>
        ) : work === null ? (
          <p className="text-muted-foreground">{msg("shared.agent.ui_loading")}</p>
        ) : work.length === 0 ? (
          <p className="text-muted-foreground">{msg("agent.native_work.empty")}</p>
        ) : (
          work.map((child) => <Child key={child.conversationId} child={child} />)
        )}
      </div>
      <DialogFooter>
        <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void read()}>
          {msg("agent.native_work.refresh")}
        </Button>
      </DialogFooter>
    </>
  );
}

function Child({ child }: { child: NativeChild }) {
  const role = child.role || msg("agent.background.kind.subagent");
  return (
    <section aria-label={role} className="flex min-w-0 flex-col gap-2">
      <h3 dir="auto" className="text-sm! font-medium!">
        {role}
      </h3>
      <p dir="auto" className="whitespace-pre-wrap break-words text-muted-foreground">
        {child.prompt}
      </p>
      {child.truncated && (
        <p className="text-xs text-muted-foreground">{msg("agent.native_work.truncated")}</p>
      )}
      {child.steps === null ? (
        <p className="text-xs text-muted-foreground">{msg("agent.native_work.no_steps")}</p>
      ) : (
        <ol className="flex flex-col gap-2 border-s ps-3">
          {child.steps.map((step) => (
            <li key={step.index} className="flex min-w-0 flex-col gap-1">
              <span dir="auto" className="text-xs font-medium text-muted-foreground">
                {words(step.type)}
                {step.status !== null && step.status !== "DONE" && ` · ${words(step.status)}`}
              </span>
              {step.toolCalls.length > 0 && (
                <code dir="ltr" className="whitespace-pre-wrap break-all text-xs">
                  {step.toolCalls.map((call) => `${call.name} ${call.input}`).join("\n")}
                </code>
              )}
              {step.text !== null && (
                <pre dir="auto" className="max-h-48 overflow-auto whitespace-pre-wrap break-words font-mono text-xs">
                  {step.text}
                </pre>
              )}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
