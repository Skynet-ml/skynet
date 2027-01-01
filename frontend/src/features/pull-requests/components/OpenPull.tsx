"use client";

import * as React from "react";

import { PullGuide, useGuidesOn } from "@/features/review-guides";
import { BackLink } from "@/shared/ui/back-link";
import { EmptyState } from "@/shared/ui/empty-state";
import { WarningCircle } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { ItemBones } from "@/shared/ui/repo-item";
import { usePull } from "../hooks/use-pull";
import { useReviewDrafts } from "../lib/drafts";
import type { ListedPull } from "../lib/map";
import { useLinkTurn } from "../lib/shown-link";
import { startPullChat } from "../lib/start-chat";
import { text } from "../text";
import { PullView } from "./PullView";

/** One pull request with its data and its actions, on the page and beside a chat. Give it a key per address. */
export function OpenPull({
  url,
  link = url,
  row,
  chatId,
  onBack,
  shown,
}: {
  url: string;
  /** The complete link, when it names a tab, a comment, a file or a commit. */
  link?: string;
  /** What the list knows, until the pull request itself comes. */
  row?: ListedPull;
  /** The chat that the pull request is linked to. */
  chatId?: string;
  onBack?: () => void;
  /** False while the pane around it is closed. */
  shown?: boolean;
}) {
  const { pull, detail, head, load, actions } = usePull(url, row, chatId, shown);
  const [drafts, setDrafts] = useReviewDrafts(url);
  const guides = useGuidesOn();
  const linkTurn = useLinkTurn(link);

  if (!pull)
    return (
      <article className="flex min-h-0 min-w-0 flex-1 flex-col">
        {onBack && (
          <div className="px-4 pt-4">
            <BackLink label={text("back")} onClick={onBack} />
          </div>
        )}
        {load === "failed" ? (
          <EmptyState
            variant="compact"
            icon={WarningCircle}
            title={text("failed_one")}
            action={{ label: text("retry"), onClick: actions.reload }}
          />
        ) : (
          <LoadingState name="pull-request" skeleton={<ItemBones />} />
        )}
      </article>
    );
  return (
    <PullView
      pull={pull}
      link={link}
      linkTurn={linkTurn}
      detail={detail}
      load={load}
      actions={actions}
      drafts={drafts}
      setDrafts={setDrafts}
      onBack={onBack}
      guide={
        guides
          ? (view) => (
              <PullGuide
                pull={pull}
                head={head}
                files={view.detail.files}
                drafts={view.drafts}
                setDrafts={view.setDrafts}
                onReview={view.openReview}
                onStartChat={(prompt) => startPullChat(pull, prompt)}
              />
            )
          : undefined
      }
    />
  );
}
