"use client";

import * as React from "react";

import { OpenPull } from "@/features/pull-requests";
import { msg } from "@/shared/lib/messages";
import { pullBase } from "@/shared/lib/pull-links";
import { GitPullRequest } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

import { useHasPulls } from "./pull-requests-tab";
import { openPaneTab, type TabProps, type TabView } from "./registry";

function PullRequestLabel() {
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <GitPullRequest aria-hidden className="size-3.5 shrink-0" />
      <span className="truncate">{msg("pull_requests.tab")}</span>
    </span>
  );
}

function PullRequestBody({ ctx, tab }: TabProps) {
  const more = useHasPulls(ctx.chatKey, 1);
  if (!tab.ref) return null;
  const url = pullBase(tab.ref) ?? tab.ref;
  return (
    <>
      {more && (
        <Button
          type="button"
          variant="plain"
          size="xs"
          className="mx-4 mt-2 self-start"
          onClick={() => openPaneTab({ kind: "pull-requests", ref: null, preview: false })}
        >
          {msg("pull_requests.all_linked")}
        </Button>
      )}
      <OpenPull key={url} url={url} link={tab.ref} chatId={ctx.chatKey ?? undefined} shown={ctx.shown} />
    </>
  );
}

/** A pull request that the chat links to. Another one of the chat takes the place of the first. */
export const pullRequestTab: TabView = {
  name: () => msg("pull_requests.tab"),
  Label: PullRequestLabel,
  Body: PullRequestBody,
};
