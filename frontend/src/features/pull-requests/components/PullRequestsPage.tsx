"use client";

import * as React from "react";
import { useSearchParams } from "next/navigation";

import { pullBase } from "@/shared/lib/pull-links";
import { usePulls } from "../hooks/use-pulls";
import { OpenPull } from "./OpenPull";
import { PullRequests } from "./PullRequests";

/** The pull requests of the projects on this Mac. `?pull=<address>` opens one. */
export function PullRequestsPage() {
  const linked = useSearchParams().get("pull");
  const [opened, setOpened] = React.useState(linked);
  const [seen, setSeen] = React.useState(linked);
  if (linked !== seen) {
    setSeen(linked);
    if (linked) setOpened(linked);
  }
  // The link can also name a tab or a comment; the list knows only the address.
  const openId = opened && (pullBase(opened) ?? opened);
  const { pulls, load, retry } = usePulls();
  return (
    <PullRequests
      pulls={pulls}
      load={load}
      openId={openId}
      onOpen={setOpened}
      onRetry={retry}
      view={
        openId && (
          <OpenPull
            key={openId}
            url={openId}
            link={opened ?? undefined}
            row={pulls.find(({ id }) => id === openId)}
            onBack={() => setOpened(null)}
          />
        )
      }
    />
  );
}
