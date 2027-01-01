"use client";

import type * as React from "react";

import { FOCUS_RING } from "@/shared/lib/focus-ring";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import type { BackgroundState } from "@/shared/lib/subagent-transcript";
import { cn } from "@/shared/lib/utils";
import {
  BACKGROUND_STATES,
  BackgroundStateLabel,
  FactDot,
} from "@/shared/ui/agent/background-state";
import {
  hasSubagentModel,
  SubagentModelChip,
  type SubagentModel,
} from "@/shared/ui/agent/subagent-model";
import { ArrowLeft, Square } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SidebarRowStatusMark } from "@/shared/ui/sidebar-row-status-mark";
import { TooltipButton } from "@/shared/ui/tooltip-button";

const WAITING_LABEL: MessageKey = "sidebar.chats.status_waiting";

/** The words for a state; a subagent that waits for the user says so, as a chat row does. */
function StateLabel({
  state,
  waiting,
  reason,
}: {
  state: BackgroundState;
  waiting?: boolean;
  reason: string | null;
}) {
  if (waiting) return <span data-state-label={state}>{msg(WAITING_LABEL)}</span>;
  return <BackgroundStateLabel state={state} reason={reason} />;
}

// The same status colors as optimization and chat rows: a running subagent shows the
// working arc, an ended one a plain dot in its status color.
export function AgentStatusDot({
  status,
  waiting,
}: {
  status: BackgroundState;
  waiting?: boolean;
}) {
  return (
    <span data-status={status} data-waiting={waiting || undefined} className="inline-flex shrink-0">
      <SidebarRowStatusMark
        status={waiting ? "question" : status === "running" ? "working" : null}
        label={msg(waiting ? WAITING_LABEL : BACKGROUND_STATES[status].label)}
        color={status === "running" ? undefined : BACKGROUND_STATES[status].color}
      />
    </span>
  );
}

// The same look as the stop button of the terminal sign-in (CliTerminal's ACTION_CLASS).
export const AGENT_STOP_CLASS =
  "size-6 text-muted-foreground duration-150 ease-out hover:bg-accent hover:text-foreground focus-visible:border-transparent focus-visible:text-primary focus-visible:ring-0 active:scale-90 active:duration-75 [&_svg]:transition-transform [&_svg]:duration-200 [&_svg]:ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:[&_svg]:transition-none";

export function AgentStopButton({ name, onStop }: { name: string; onStop: () => void }) {
  return (
    <TooltipButton tooltip={msg("agent.subagents.stop")}>
      <Button
        type="button"
        variant="ghost"
        size="icon-xs"
        onClick={onStop}
        aria-label={formatMsg("agent.background.stop_named", { title: name })}
        className={AGENT_STOP_CLASS}
      >
        <Square className="size-3.5" aria-hidden="true" />
      </Button>
    </TooltipButton>
  );
}

/** A row's state label and time, after its name. */
export function AgentRowFacts({
  state,
  waiting,
  elapsed,
  format,
  reason = null,
}: {
  state: BackgroundState;
  waiting?: boolean;
  elapsed: number | null;
  format: (ms: number) => string;
  reason?: string | null;
}) {
  return (
    <span className="flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
      <StateLabel state={state} waiting={waiting} reason={reason} />
      {elapsed !== null && (
        <>
          <FactDot />
          <span data-elapsed className="tabular-nums">
            {format(elapsed)}
          </span>
        </>
      )}
    </span>
  );
}

/** What the row and the header of a chat beside the main chat both show. */
interface AgentChatFacts {
  name: string;
  /** Null for a chat with no message yet: it has no state to show. */
  state: BackgroundState | null;
  waiting?: boolean;
  reason?: string | null;
  elapsed: number | null;
  format: (ms: number) => string;
  model?: SubagentModel;
  fallback?: SubagentModel;
  /** Shows Stop while the chat runs. */
  onStop?: () => void;
}

/** The row of a chat beside the main chat: a subagent or a side chat. */
export function AgentChatRow({
  id,
  name,
  icon,
  state,
  waiting,
  reason = null,
  elapsed,
  format,
  detail,
  model,
  fallback,
  openLabel,
  onOpen,
  onOpenAlternate,
  onStop,
  actions,
}: AgentChatFacts & {
  id: string;
  icon: React.ReactNode;
  /** What it does now, or how it ended. */
  detail?: string | null;
  /** The name of the row's button for a screen reader. */
  openLabel: string;
  onOpen: () => void;
  /** Opens the chat in the other place: a middle click, or a click or Enter with Cmd or Ctrl. */
  onOpenAlternate?: () => void;
  /** Icon buttons at the end of the row, before Stop. */
  actions?: React.ReactNode;
}) {
  return (
    <li
      data-subagent={id}
      className="flex items-start gap-2 rounded-md px-2 py-1.5 hover:bg-accent/50"
    >
      <button
        type="button"
        data-opens={id}
        onClick={(event) =>
          onOpenAlternate && (event.metaKey || event.ctrlKey) ? onOpenAlternate() : onOpen()
        }
        onMouseDown={(event) => {
          // A middle press starts the automatic scroll of the browser.
          if (onOpenAlternate && event.button === 1) event.preventDefault();
        }}
        onAuxClick={(event) => {
          if (event.button === 1) onOpenAlternate?.();
        }}
        onKeyDown={(event) => {
          if (!onOpenAlternate || event.key !== "Enter" || !(event.metaKey || event.ctrlKey)) return;
          event.preventDefault();
          onOpenAlternate();
        }}
        aria-label={openLabel}
        className={cn(
          FOCUS_RING,
          "flex min-w-0 flex-1 cursor-pointer flex-col gap-0.5 rounded-sm text-start",
        )}
      >
        <span className="flex min-w-0 items-center gap-2 text-sm">
          {state && <AgentStatusDot status={state} waiting={waiting} />}
          {icon}
          {/* As wide as its text, so a name in the other direction stays beside the icon. */}
          <span className="flex min-w-0 flex-1">
            <span data-name dir="auto" className="min-w-0 truncate font-medium">
              {name}
            </span>
          </span>
          {state && (
            <AgentRowFacts
              state={state}
              waiting={waiting}
              elapsed={elapsed}
              format={format}
              reason={reason}
            />
          )}
        </span>
        {detail && (
          <span data-detail className="truncate ps-3.5 text-xs text-muted-foreground">
            {detail}
          </span>
        )}
        {model && hasSubagentModel(model, fallback) && (
          <span className="flex min-w-0 items-center ps-3.5 text-[0.6875rem] text-muted-foreground">
            <SubagentModelChip model={model} fallback={fallback} />
          </span>
        )}
      </button>
      {actions}
      {state === "running" && onStop && <AgentStopButton name={name} onStop={onStop} />}
    </li>
  );
}

/** The header above such a chat: Back, its name and facts, and Stop while it runs. */
export function AgentChatHeader({
  name,
  state,
  waiting,
  reason = null,
  elapsed,
  format,
  model,
  fallback,
  backLabel,
  onBack,
  onStop,
  actions,
}: AgentChatFacts & {
  backLabel: string;
  onBack: () => void;
  /** Icon buttons at the end of the header, before Stop. */
  actions?: React.ReactNode;
}) {
  return (
    <header className="flex items-start gap-2 border-b border-border/40 px-3 py-2">
      <TooltipButton tooltip={backLabel}>
        <button
          type="button"
          data-back
          onClick={onBack}
          aria-label={backLabel}
          className="group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 mt-0.5 inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-soft focus-visible:ring-2 focus-visible:ring-ring transition-colors duration-150 ease-out hover:bg-accent motion-reduce:transition-none"
        >
          <ArrowLeft
            className="size-3.5 rtl:-scale-x-100 group-hover/btn:-translate-x-0.5 rtl:group-hover/btn:translate-x-0.5"
            aria-hidden="true"
          />
        </button>
      </TooltipButton>
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span data-name dir="auto" className="max-w-full self-start truncate text-sm font-medium">
          {name}
        </span>
        {state && (
          <span className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs text-muted-foreground">
            <span data-status-label={state} className="inline-flex shrink-0 items-center gap-1.5">
              {/* The label reads the state out; the dot's own name would say it twice. */}
              <span aria-hidden="true" className="inline-flex">
                <AgentStatusDot status={state} waiting={waiting} />
              </span>
              <StateLabel state={state} waiting={waiting} reason={reason} />
            </span>
            {elapsed !== null && (
              <>
                <FactDot />
                <span className="shrink-0 tabular-nums">{format(elapsed)}</span>
              </>
            )}
            {model && hasSubagentModel(model, fallback) && (
              <>
                <FactDot />
                <SubagentModelChip model={model} fallback={fallback} />
              </>
            )}
          </span>
        )}
      </div>
      {actions}
      {state === "running" && onStop && <AgentStopButton name={name} onStop={onStop} />}
    </header>
  );
}
