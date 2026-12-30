"use client";

import * as React from "react";

import { OpenPull } from "@/features/pull-requests";
import { msg } from "@/shared/lib/messages";
import { GitPullRequest } from "@/shared/ui/icons";

import type { TabProps, TabView } from "./registry";

function PullRequestLabel() {
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <GitPullRequest aria-hidden className="size-3.5 shrink-0" />
      <span className="truncate">{msg("pull_requests.tab")}</span>
    </span>
  );
}

function PullRequestBody({ ctx, tab }: TabProps) {
  return tab.ref ? (
    <OpenPull key={tab.ref} url={tab.ref} chatId={ctx.chatKey ?? undefined} />
  ) : null;
}

/** A pull request that the chat links to. Another one of the chat takes the place of the first. */
export const pullRequestTab: TabView = {
  name: () => msg("pull_requests.tab"),
  Label: PullRequestLabel,
  Body: PullRequestBody,
};
