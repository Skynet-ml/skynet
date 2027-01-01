"use client";

import * as React from "react";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { canReadPull, readPull, type LinkedPull } from "@/shared/lib/in-app-links";
import { formatMsg, msg } from "@/shared/lib/messages";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/shared/ui/primitives/hover-card";
import { pullMark, StateIcon, stateName } from "@/shared/ui/pull-state";
import { Bone } from "@/shared/ui/skeleton";

/** The hosts write the same verdict in more than one way. */
function verdict(review: string | null): string {
  const said = review?.trim().toLowerCase().replaceAll("_", "-");
  if (said === "approved") return msg("pull_requests.did_approve");
  if (said === "changes-requested") return msg("pull_requests.did_request-changes");
  return msg(review ? "pull_requests.did_comment" : "pull_card.comment");
}

function Subject({ pull }: { pull: LinkedPull }) {
  const { subject } = pull;
  if (subject?.kind === "comment")
    return (
      <>
        <p className="text-muted-foreground">
          <bdi>{subject.author}</bdi>{" "}
          · {verdict(subject.review)} ·{" "}
          {formatRelativeTime(subject.createdAt)}
        </p>
        <p dir="auto" className="line-clamp-4 break-words">
          {subject.text}
        </p>
      </>
    );
  if (subject?.kind === "commit")
    return (
      <>
        <p dir="auto" className="line-clamp-2 break-words text-sm font-medium">
          {subject.title}
        </p>
        <p className="text-muted-foreground">
          <bdi dir="ltr" className="font-mono">
            {subject.oid.slice(0, 7)}
          </bdi>
          {subject.author && (
            <>
              {" · "}
              <bdi>{subject.author}</bdi>
            </>
          )}
          {" · "}
          {formatRelativeTime(subject.createdAt)}
        </p>
      </>
    );
  return (
    <>
      <p dir="auto" className="line-clamp-2 break-words text-sm font-medium">
        {pull.title}
      </p>
      <p className="text-muted-foreground">
        <bdi>{pull.author}</bdi> ·{" "}
        {formatMsg("pull_card.opened", { time: formatRelativeTime(pull.createdAt) })}
      </p>
    </>
  );
}

/** The card reads only while it shows, so a page of links asks for nothing. */
function PullCardBody({ url }: { url: string }) {
  const [pull, setPull] = React.useState<LinkedPull | "failed" | null>(null);
  React.useEffect(() => {
    let gone = false;
    readPull(url).then(
      (read) => !gone && setPull(read),
      () => !gone && setPull("failed"),
    );
    return () => {
      gone = true;
    };
  }, [url]);
  if (pull === "failed")
    return (
      <bdi dir="ltr" className="block break-all text-muted-foreground">
        {url}
      </bdi>
    );
  if (!pull)
    return (
      <div aria-hidden className="space-y-2">
        <Bone className="h-3 w-1/2" />
        <Bone className="h-4 w-full" />
        <Bone className="h-3 w-1/3" />
      </div>
    );
  const mark = pullMark(pull.state);
  return (
    <>
      <p className="flex min-w-0 items-center gap-1.5 text-muted-foreground">
        <bdi dir="ltr" className="min-w-0 truncate">
          {pull.repository} #{pull.number}
        </bdi>
        <span aria-hidden className="contents">
          <StateIcon pull={mark} className="size-3.5" />
        </span>
        {stateName(mark)}
      </p>
      <Subject pull={pull} />
    </>
  );
}

/** Shows a link's pull request over the link. Without a chat that can read it, nothing opens. */
export function PullCard({ url, children }: { url: string; children: React.ReactElement }) {
  const [open, setOpen] = React.useState(false);
  return (
    <HoverCard open={open} onOpenChange={(next) => setOpen(next && canReadPull())}>
      <HoverCardTrigger asChild>{children}</HoverCardTrigger>
      <HoverCardContent>
        <PullCardBody url={url} />
      </HoverCardContent>
    </HoverCard>
  );
}
