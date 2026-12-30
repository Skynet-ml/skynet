"use client";

import * as React from "react";
import { useSearchParams } from "next/navigation";

import { usePulls } from "../hooks/use-pulls";
import { OpenPull } from "./OpenPull";
import { PullRequests } from "./PullRequests";

/** The pull requests of the projects on this Mac. `?pull=<address>` opens one. */
export function PullRequestsPage() {
  const linked = useSearchParams().get("pull");
  const [openId, setOpenId] = React.useState(linked);
  const [seen, setSeen] = React.useState(linked);
  if (linked !== seen) {
    setSeen(linked);
    if (linked) setOpenId(linked);
  }
  const { pulls, load, retry } = usePulls();
  return (
    <PullRequests
      pulls={pulls}
      load={load}
      openId={openId}
      onOpen={setOpenId}
      onRetry={retry}
      view={
        openId && (
          <OpenPull
            key={openId}
            url={openId}
            row={pulls.find(({ id }) => id === openId)}
            onBack={() => setOpenId(null)}
          />
        )
      }
    />
  );
}
