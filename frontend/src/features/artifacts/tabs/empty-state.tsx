"use client";

/** The empty-tab line and its one ask action, shared by the Tasks and Library tabs (SKY-1154). */

import * as React from "react";

import { Button } from "@/shared/ui/primitives/button";

import type { TabContext } from "./registry";

/**
 * Send a prompt to the chat's agent and show the chat, once per tab and chat.
 *
 * Args:
 *   ctx: The pane's context.
 *   id: The tab whose ask action this is.
 *   prompt: The prompt for the agent.
 *
 * Returns:
 *   The action, or undefined when the pane cannot reach the agent. Each send is a
 *   paid agent turn, so the pane lets each tab send once in a chat.
 */
export function askAgent(
  ctx: TabContext,
  id: "tasks" | "library",
  prompt: () => string,
): (() => void) | undefined {
  const send = ctx.onSendError;
  if (!send) return undefined;
  // Two clicks before the next render share this closure, so the flag stops the second one.
  let sent = false;
  return () => {
    if (sent || ctx.asked.has(id)) return;
    sent = true;
    ctx.markAsked(id);
    send(prompt());
    ctx.onShowChat?.();
  };
}

/**
 * Show one line and an optional action.
 *
 * Args:
 *   text: The line.
 *   action: The button label; required with onAction.
 *   onAction: The action; without it no button shows.
 *   disabled: The action already ran.
 */
export function EmptyState({
  text,
  disabled = false,
  ...rest
}: { text: string; disabled?: boolean } & (
  | { action: string; onAction: () => void }
  | { action?: string; onAction?: undefined }
)) {
  return (
    <div data-empty className="flex flex-col items-start gap-2 p-1">
      <p className="text-sm text-muted-foreground">{text}</p>
      {rest.onAction && (
        <Button variant="outline" size="xs" disabled={disabled} onClick={rest.onAction}>
          {rest.action}
        </Button>
      )}
    </div>
  );
}
