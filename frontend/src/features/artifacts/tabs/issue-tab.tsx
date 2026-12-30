"use client";

import * as React from "react";

import { OpenIssue } from "@/features/issues";
import { msg } from "@/shared/lib/messages";
import { Target } from "@/shared/ui/icons";

import type { TabProps, TabView } from "./registry";

function IssueLabel() {
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <Target aria-hidden className="size-3.5 shrink-0" />
      <span className="truncate">{msg("issues.tab")}</span>
    </span>
  );
}

function IssueBody({ tab }: TabProps) {
  return tab.ref ? <OpenIssue key={tab.ref} id={tab.ref} /> : null;
}

/** An issue that the chat links to. Another issue of the chat takes the place of the first. */
export const issueTab: TabView = {
  name: () => msg("issues.tab"),
  Label: IssueLabel,
  Body: IssueBody,
};
