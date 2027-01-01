"use client";

import * as React from "react";

import { ChatRun } from "@/features/workflows";
import { msg } from "@/shared/lib/messages";
import { FlowArrow } from "@/shared/ui/icons";

import type { TabProps, TabView } from "./registry";

function WorkflowLabel() {
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <FlowArrow aria-hidden className="size-3.5 shrink-0" />
      <span className="truncate">{msg("workflows.tab")}</span>
    </span>
  );
}

function WorkflowBody({ ctx }: TabProps) {
  return ctx.chatKey ? <ChatRun key={ctx.chatKey} chatId={ctx.chatKey} shown={ctx.shown} /> : null;
}

/** The workflow run that the chat belongs to. */
export const workflowTab: TabView = {
  name: () => msg("workflows.tab"),
  Label: WorkflowLabel,
  Body: WorkflowBody,
};
