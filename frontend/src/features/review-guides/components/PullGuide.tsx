"use client";

import * as React from "react";

import type { HostedPull } from "@/features/local-engine/types";
import { useSettingsActions } from "@/features/settings";
import { msg } from "@/shared/lib/messages";
import { EmptyState } from "@/shared/ui/empty-state";
import { WarningCircle } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { ItemBones } from "@/shared/ui/repo-item";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { cliName, useGuideModel } from "../hooks/use-writer";
import { useGuide } from "../lib/guide-store";
import { useGuideProgress } from "../lib/progress";
import { guidePrompt } from "../lib/prompt";
import type { Guide, GuideDraft, GuideFile, SetGuideDrafts } from "../types";
import { ReviewGuide } from "./ReviewGuide";

/** The Guide tab of one pull request, with its data. */
export function PullGuide({
  pull,
  head,
  files,
  drafts,
  setDrafts,
  onReview,
  onStartChat,
}: {
  pull: Omit<HostedPull, "reviewRequested">;
  /** The newest commit; null when the host did not tell it. */
  head: string | null;
  files: GuideFile[];
  drafts: GuideDraft[];
  setDrafts: SetGuideDrafts;
  onReview?: () => void;
  /** Opens a chat with this draft. False when none opened. */
  onStartChat: (prompt: string) => Promise<boolean>;
}) {
  const { state, failed, reload, write } = useGuide(pull.url, pull, head);
  const { model, failed: noModel, retry } = useGuideModel();
  const { openTo } = useSettingsActions();
  const mayWrite = usePairedMay("POST /local/engine/v1/reviewGuides/write");
  const mayAsk = usePairedMay("POST /local/engine/v1/pullRequests/prepare");
  const written = state?.guide ?? null;
  const [progress, onProgress] = useGuideProgress(pull.url, written?.writtenAt ?? "");
  const guide = React.useMemo<Guide | null>(
    () =>
      written && {
        head: written.head,
        writtenAt: written.writtenAt,
        writer: cliName(written.model),
        stops: written.stops.map((stop, n) => ({
          ...stop,
          id: `${written.writtenAt}:${n}`,
          excerpts: [...stop.excerpts],
          files: [...stop.files],
          notes: [...stop.notes],
          questions: [...stop.questions],
        })),
      },
    [written],
  );

  if (failed || noModel)
    return (
      <EmptyState
        variant="compact"
        icon={WarningCircle}
        title={msg("review_guides.load_failed")}
        action={{
          label: msg("review_guides.retry"),
          onClick: () => {
            if (failed) void reload();
            if (noModel) retry();
          },
        }}
      />
    );
  if (!state || !model) return <LoadingState name="review-guide" skeleton={<ItemBones />} />;
  return (
    <ReviewGuide
      guide={guide}
      run={state.run?.status === "running" ? { ...state.run, activity: null } : state.run}
      head={head ?? state.head ?? ""}
      files={files}
      writer={cliName(model)}
      progress={progress}
      onProgress={onProgress}
      drafts={drafts}
      setDrafts={setDrafts}
      onWrite={mayWrite ? () => void write() : undefined}
      onAsk={
        mayAsk
          ? (question) =>
              onStartChat(
                guidePrompt(pull, guide ? guide.stops.indexOf(question.stop) + 1 : 1, question),
              )
          : undefined
      }
      onSettings={() => openTo("chat")}
      onReview={onReview}
    />
  );
}
