"use client";

import * as React from "react";
import dynamic from "next/dynamic";

import { cliLabel, isCliProvider } from "@/features/local-runtime";
import { msg } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { StepRow } from "@/shared/ui/agent/activity-steps";
import { CircleNotch, Wrench } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/shared/ui/primitives/dialog";
import { fetchCliSessionChat } from "../hooks/use-plan-calibration";
import type { CliChatMessage, CliChatTool, CliSessionChat } from "../lib/calibration";

// The markdown parser loads only when a chat opens, as in the agent panel.
const MessageMarkdown = dynamic(() => import("@/shared/ui/agent/message-markdown").then((m) => m.MessageMarkdown), {
  ssr: false,
});

const CODE_BOX = "max-h-36 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border/60 bg-muted/30 px-2.5 py-1.5 font-mono text-xs";

/** The display name of a stopped CLI, or its process label when it is not a known CLI. */
export function cliName(label: string): string {
  return isCliProvider(label) ? cliLabel(label) : label;
}

/** The mark on a text or tool call the backend shortened. */
function Clipped() {
  return <span className="text-xs text-muted-foreground">{msg("planCalibration.session.clipped")}</span>;
}

/** One tool call as an agent-panel step that opens to its input and output. */
function ToolStep({ call }: { call: CliChatTool }) {
  return (
    <StepRow
      icon={Wrench}
      label={<bdi dir="ltr">{call.name}</bdi>}
      status={call.is_error ? "error" : "done"}
      errorLabel={msg("planCalibration.session.toolFailed")}
      marks={call.clipped ? <Clipped /> : undefined}
    >
      <div className="flex flex-col gap-2 py-1">
        {call.input && (
          <div className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">{msg("planCalibration.session.input")}</span>
            <pre dir="ltr" className={CODE_BOX}>{call.input}</pre>
          </div>
        )}
        {call.output !== null && (
          <div className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">{msg("planCalibration.session.output")}</span>
            <pre dir="ltr" className={cn(CODE_BOX, call.is_error && "text-[var(--warning)]")}>{call.output}</pre>
          </div>
        )}
      </div>
    </StepRow>
  );
}

/** One chat message in the agent-panel look: a user bubble, assistant markdown or a tool step. */
function ChatMessage({ message }: { message: CliChatMessage }) {
  if (message.role === "tool") return <ToolStep call={message} />;
  if (message.role === "user") {
    return (
      <div className="flex flex-col items-end gap-1">
        <div className="max-w-[80%] rounded-[22px] rounded-ee-[4px] bg-primary-fill px-4 py-2.5 text-sm leading-[1.45] text-primary-foreground">
          <bdi dir="auto" className="block whitespace-pre-wrap break-words">{message.text}</bdi>
        </div>
        {message.clipped && <Clipped />}
      </div>
    );
  }
  return (
    <div dir="auto" className="flex flex-col gap-1 text-sm">
      <React.Suspense fallback={<span className="whitespace-pre-wrap">{message.text}</span>}>
        <MessageMarkdown content={message.text} />
      </React.Suspense>
      {message.clipped && <Clipped />}
    </div>
  );
}

/** A read-only chat: the cap note, then each message oldest first. */
export function CliChatView({ chat }: { chat: CliSessionChat }) {
  if (chat.messages.length === 0) {
    return <p className="text-sm text-muted-foreground">{msg("planCalibration.session.empty")}</p>;
  }
  return (
    <div className="flex flex-col gap-4">
      {chat.total > chat.messages.length && (
        <p className="text-xs text-muted-foreground">
          {msg("planCalibration.session.capped", { shown: chat.messages.length, total: chat.total })}
        </p>
      )}
      {chat.messages.map((message, index) => (
        <ChatMessage key={`${message.role}:${index}`} message={message} />
      ))}
    </div>
  );
}

/**
 * A dialog with the full chat of a CLI process that a start stops. It reads
 * the chat when it opens, by pid only, and never changes it.
 */
export function CliSessionChatDialog({
  pid,
  cli,
  title,
  open,
  onOpenChange,
  load = fetchCliSessionChat,
}: {
  pid: number;
  cli: string;
  title: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  load?: (pid: number) => Promise<CliSessionChat>;
}) {
  const [chat, setChat] = React.useState<CliSessionChat | null>(null);
  const [failed, setFailed] = React.useState(false);

  React.useEffect(() => {
    if (!open) return;
    let live = true;
    setChat(null);
    setFailed(false);
    load(pid).then(
      // A transition lets a long chat render yield, so the close X stays responsive.
      (next) => live && React.startTransition(() => setChat(next)),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [open, pid, load]);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {/* Only the chat scrolls, so the header and the close X stay in place. */}
      <DialogContent
        dir={getActiveDir()}
        className="grid-rows-[auto_minmax(0,1fr)] overflow-hidden sm:max-w-[min(48rem,92vw)]"
      >
        <DialogHeader>
          <DialogTitle>
            <bdi>{title}</bdi>
          </DialogTitle>
          <DialogDescription>
            {msg("planCalibration.session.readOnly", { cli: cliName(cli) })}
          </DialogDescription>
        </DialogHeader>
        <div className="-me-3 min-h-0 overflow-y-auto overscroll-contain pe-3">
          {failed && <InlineErrorRow message={msg("planCalibration.session.loadFailed")} />}
          {!failed && !chat && (
            <p aria-live="polite" className="flex items-center gap-1.5 text-sm text-muted-foreground">
              <CircleNotch className="size-4 shrink-0 animate-spin" aria-hidden="true" />
              {msg("planCalibration.session.loading")}
            </p>
          )}
          {chat && (
            <div className="animate-in fade-in-0 duration-200 ease-out">
              <CliChatView chat={chat} />
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
