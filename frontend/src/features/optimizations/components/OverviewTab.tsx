"use client";

import { TaskProgress } from "@/shared/ui/task-progress";
import { PingDot } from "@/shared/ui/ping-dot";
import { memo, useEffect, useMemo } from "react";
import dynamic from "next/dynamic";
import { TrendUp } from "@/shared/ui/icons";
import { Card, CardContent, CardHeader, CardTitle } from "@/shared/ui/primitives/card";
import { AnimatedNumber, FadeIn, TiltCard } from "@/shared/ui/motion";
import { HelpTip } from "@/shared/ui/help-tip";
import {
  blackboxBaselineScore,
  blackboxBestScore,
  runScoreDecimals,
} from "@/shared/lib/blackbox-scores";
import type {
  BlackboxStrategy,
  OptimizationPayloadResponse,
  OptimizationStatusResponse,
} from "@/shared/types/api";
import type { PipelineStage } from "../constants";
import { detectStage } from "../lib/detect-stage";
import { planPipelineStages, stageInPlan } from "../lib/pipeline-plan";
import { formatBlackboxDelta, formatBlackboxScore, sentenceCase } from "@/shared/lib";
import { tip } from "@/shared/lib/tooltips";
import { TERMS } from "@/shared/lib/terms";
import type { ScorePoint } from "../lib/extract-scores";
import { PipelineStages, PipelineStagesBone, computeStageTimestamps } from "./PipelineStages";
import { ClimbPanel, TrajectoryPanel, climbEngineOf } from "@/features/trajectory";
import { formatMsg, msg } from "@/shared/lib/messages";
import { buildBlackboxTrajectoryContext } from "../lib/blackbox-trajectory";
import { describeBlackboxArtifact } from "../lib/blackbox-artifact";
import { buildVersions, versionForPrompt } from "../lib/blackbox-versions";
import { VersionFeedback } from "./BlackboxFinalScores";
import { sideInfoFeedback, sideInfoNamedScores } from "@/shared/lib/blackbox-scores";
import { RepoCandidateBrowser } from "./RepoCandidateBrowser";
import type { ApiSource } from "@/shared/lib/api-route";
import type { Wait } from "@/shared/hooks/use-wait";
import { ScoreChartLegend } from "@/shared/ui/score-chart-legend";
import { ChartSkeleton, SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { rememberRunShape, stageShapes, useRunShapeHint } from "../lib/run-kind-hint";

const ScoreChart = dynamic(() => import("@/shared/ui/score-chart").then((m) => m.ScoreChart), {
  ssr: false,
  loading: () => <ChartSkeleton height="100%" />,
});

function OverviewTabImpl({
  job,
  isActive,
  scorePoints,
  payload,
  payloadPending = false,
  payloadWait = null,
  source,
  replay = false,
}: {
  job: OptimizationStatusResponse;
  isActive: boolean;
  scorePoints: ScorePoint[];
  // The submitted payload: a black-box run's recipe and cases tell the
  // candidate tree what a candidate is and whether per-case scores exist.
  payload?: OptimizationPayloadResponse | null;
  payloadPending?: boolean;
  payloadWait?: Wait | null;
  // Where the run lives; panels that read more of the run follow it.
  source?: ApiSource;
  // Whether the viewer can open the run's step log (see canReplay).
  replay?: boolean;
}) {
  const metrics = job.latest_metrics ?? {};
  const isRepo = payload?.payload?.recipe === "repo";
  const blackboxTrajectory = useMemo(() => {
    const context = buildBlackboxTrajectoryContext(job.blackbox_result ?? null, payload ?? null);
    const versions = job.blackbox_result ? buildVersions(job.blackbox_result) : [];
    const renderVersionFeedback = (prompt: Record<string, string>) => {
      const version = versionForPrompt(versions, prompt);
      if (!version) return null;
      const hasFeedback =
        sideInfoFeedback(version.sideInfo) !== null ||
        Object.keys(sideInfoNamedScores(version.sideInfo)).length > 0;
      return hasFeedback ? <VersionFeedback sideInfo={version.sideInfo} /> : null;
    };
    if (!isRepo) return { ...context, renderVersionFeedback };
    return {
      ...context,
      renderVersionFeedback,
      isRepository: replay,
      renderRepoVersion: (prompt: Record<string, string>) => (
        <RepoCandidateBrowser
          optimizationId={job.optimization_id}
          versions={versions}
          prompt={prompt}
        />
      ),
    };
  }, [isRepo, job.blackbox_result, job.optimization_id, payload, replay]);
  const scoreChartArtifact = useMemo(
    () => describeBlackboxArtifact(job.blackbox_result ?? null, payload ?? null),
    [job.blackbox_result, payload],
  );
  // A hill-climbing lane (AutoResearch, ShinkaEvolve) gets the
  // climb view instead of the tree; the lane that produced the newest
  // versions decides.
  const strategyEngine = (payload?.payload.strategy as Partial<BlackboxStrategy> | undefined)
    ?.engine;
  const climbEngine = climbEngineOf(
    job.progress_events ?? [],
    job.blackbox_result?.engine_used ?? null,
    strategyEngine ?? null,
  );
  const showClimb = climbEngine !== null;
  const stagePlan = planPipelineStages(job, payload);
  // Before its first lane, only the payload tells how many stages the run has.
  const stagesUnknown =
    payloadPending &&
    !job.blackbox_result &&
    !job.progress_events?.some((e) => e.event === "lane_started");
  const shapeHint = useRunShapeHint(job.optimization_id);
  const currentStage = stageInPlan(stagePlan, job.status === "success" ? "done" : detectStage(job));
  const stageTs = computeStageTimestamps(
    job.progress_events ?? [],
    job.started_at,
    job.status === "stopped" ? null : job.completed_at,
  );
  // A pending job sits in the queue unclaimed: nothing has started, so no
  // stage may read as in progress even though the status counts as active.
  const isQueued = job.status === "pending";
  const stagesActive = !isQueued && isActive;
  const stagesFailed = job.status === "failed" || job.status === "cancelled";

  // Black-box runs persist their scores on `blackbox_result` (raw scorer
  // values, not percentages).
  const bbResult = job.blackbox_result ?? null;
  const baseline = blackboxBaselineScore(bbResult);
  const optimized = blackboxBestScore(bbResult);
  // SKY-750: the improvement is positive when the run got better, so a
  // minimize run counts a lower score as a gain.
  const minimizes = bbResult?.direction === "minimize";
  const rawGain = (base: number, best: number) => (minimizes ? base - best : best - base);
  const improvement =
    bbResult?.metric_improvement ??
    (baseline != null && optimized != null ? rawGain(baseline, optimized) : undefined);
  // A stage the flow never ran (a black-box run measures no baseline without
  // a starting point) must not read as completed once the run is past it.
  const stageIndex = (stage: PipelineStage | "done") =>
    stage === "done" ? stagePlan.length : stagePlan.findIndex((s) => s.key === stage);
  // SKY-751: a successful run with a starting point ran both final scoring
  // stages; a missing score there means a failed case, not a skipped stage.
  const runSucceeded = job.status === "success" && bbResult?.seed_candidate != null;
  const skippedStages: PipelineStage[] = [];
  if (
    baseline == null &&
    !runSucceeded &&
    stageIndex("baseline") !== -1 &&
    stageIndex(currentStage) > stageIndex("baseline")
  )
    skippedStages.push("baseline");
  if (optimized == null && currentStage === "done" && !stagesFailed && !runSucceeded)
    skippedStages.push("evaluating");
  // An auto black-box run that ended without a handoff never refined.
  if (
    stageIndex("refining") !== -1 &&
    stageIndex(currentStage) > stageIndex("refining") &&
    !job.progress_events?.some((e) => e.event === "lane_handoff")
  )
    skippedStages.push("refining");
  const scoresReady = bbResult != null && baseline != null && optimized != null;
  const decimals = useMemo(
    () =>
      runScoreDecimals({
        progress_events: job.progress_events,
        blackbox_result: job.blackbox_result,
      }),
    [job.progress_events, job.blackbox_result],
  );

  // The score cards show "—" until each metric is genuinely evaluated. Never a stale or interpolated value, so a stalled or
  // unfinished run reads honestly. Improvement only resolves once both the
  // baseline and the optimized score exist, keeping the three cards coherent.
  const displayImprovement =
    baseline != null && optimized != null
      ? (improvement ?? rawGain(baseline, optimized))
      : undefined;
  // SKY-751: a finished version with a failed case has no score; it says so, never 0.
  // A run with no starting point measures no baseline, so it shows no cards.
  // Only a successful run had its final run, so only there a missing score
  // means "no score"; a stopped or failed run never measured it.
  const showScore = (score: number | null | undefined) =>
    score == null && runSucceeded
      ? msg("optimization.overview.no_score")
      : formatBlackboxScore(score, decimals);
  const showScoreCards =
    scoresReady || runSucceeded || ((stagesActive || job.status === "stopped") && baseline != null);

  const viewStatus: "queued" | "running" | "success" | "failed" | "cancelled" | "other" = (() => {
    if (isQueued) return "queued";
    if (isActive) return "running";
    if (job.status === "cancelled") return "cancelled";
    if (job.status === "failed") return "failed";
    return "other";
  })();
  const showStatusLine =
    job.status !== "stopped" && job.recovery?.state !== "recovering" && viewStatus !== "other";
  // A run with no scorer-run cap reports a count with no total or percent (SKY-1032).
  const showProgress = stagesActive && (metrics.tqdm_percent != null || metrics.tqdm_n != null);
  const showProgression = scorePoints.length > 1;

  // The next loading skeleton draws only the parts this run really shows.
  useEffect(() => {
    rememberRunShape(job.optimization_id, {
      parts: {
        status: showStatusLine,
        progress: showProgress,
        scores: showScoreCards,
        progression: showProgression,
      },
    });
  }, [job.optimization_id, showStatusLine, showProgress, showScoreCards, showProgression]);

  // A fragment: the run page measures each block for its next skeleton, so the
  // blocks must be the tab panel's own children.
  return (
    <>
      {showStatusLine && (
        <FadeIn direction="none">
          <p className="text-sm text-muted-foreground">
            {viewStatus === "queued"
              ? formatMsg("optimization.overview.queued", { p1: TERMS.optimization })
              : viewStatus === "running"
                ? formatMsg("auto.features.optimizations.components.overviewtab.template.1", {
                    p1: TERMS.optimization,
                  })
                : viewStatus === "cancelled"
                  ? formatMsg("auto.features.optimizations.components.overviewtab.template.2", {
                      p1: TERMS.optimization,
                    })
                  : formatMsg("auto.features.optimizations.components.overviewtab.template.3", {
                      p1: TERMS.optimization,
                    })}
          </p>
        </FadeIn>
      )}

      {showProgress &&
        (() => {
          const tqdmPercent = metrics.tqdm_percent as number | null | undefined;
          const tqdmN = metrics.tqdm_n as number | undefined;
          const tqdmTotal = metrics.tqdm_total as number | null | undefined;

          return (
            <FadeIn direction="none">
              <div className="rounded-xl border border-border bg-card px-4 py-3.5">
                <TaskProgress
                  icon={<PingDot size="sm" />}
                  label={msg("optimization.progress.blackbox")}
                  aria-label={msg("optimization.progress.blackbox")}
                  value={tqdmPercent}
                  max={100}
                  count={
                    tqdmPercent != null ? (
                      <>
                        <AnimatedNumber
                          value={tqdmPercent}
                          format={(value) => `${value.toFixed(0)}%`}
                        />{" "}
                        <span className="text-muted-foreground">
                          <AnimatedNumber value={tqdmN ?? 0} format={(value) => value.toFixed(0)} />
                          {`/${tqdmTotal ?? "?"}`}
                        </span>
                      </>
                    ) : (
                      tqdmN != null && (
                        <AnimatedNumber value={tqdmN} format={(value) => value.toFixed(0)} />
                      )
                    )
                  }
                />
              </div>
            </FadeIn>
          );
        })()}

      {stagesUnknown ? (
        <div className="relative">
          <SkeletonStatus>
            <PipelineStagesBone stages={stageShapes(shapeHint)} />
          </SkeletonStatus>
          <WaitProgress floating wait={payloadWait} label={msg("agent_run.loading")} />
        </div>
      ) : (
        <FadeIn direction="none" delay={0.05}>
          <PipelineStages
            plan={stagePlan}
            currentStage={currentStage}
            stageTs={stageTs}
            startedAt={job.started_at}
            isActive={stagesActive}
            isFailed={stagesFailed}
            skippedStages={skippedStages}
            hintKey={job.optimization_id}
          />
        </FadeIn>
      )}

      {showScoreCards && (
        <FadeIn direction="none" className="grid grid-cols-1 lg:grid-cols-3 gap-4">
          <TiltCard className=" rounded-xl border border-border/50 bg-card p-6 text-center">
            <p className="text-[0.6875rem] text-muted-foreground mb-2 font-medium tracking-wide rtl:tracking-normal">
              <HelpTip text={tip("blackbox.score.baseline")}>
                {sentenceCase(TERMS.baselineScore)}
              </HelpTip>
            </p>
            <p dir="ltr" className="text-3xl font-mono font-bold tabular-nums">
              {showScore(baseline)}
            </p>
          </TiltCard>
          <TiltCard className="rounded-xl border on-primary p-6 text-center">
            <p className="text-[0.6875rem] text-muted-foreground mb-2 font-medium tracking-wide rtl:tracking-normal">
              <HelpTip text={tip("blackbox.score.optimized")}>
                {sentenceCase(TERMS.optimizedScore)}
              </HelpTip>
            </p>
            <p dir="ltr" className="text-3xl font-mono font-bold text-primary tabular-nums">
              {showScore(optimized)}
            </p>
            {minimizes && (
              <p className="mt-1 text-[0.6875rem] text-muted-foreground">
                {msg("optimization.overview.lower_is_better")}
              </p>
            )}
          </TiltCard>
          <TiltCard
            className={`rounded-xl border p-6 text-center ${(displayImprovement ?? 0) >= 0 ? "border-border bg-muted/50" : "border-[var(--danger-border)] bg-[var(--danger-dim)]"}`}
          >
            <p className="text-[0.6875rem] text-muted-foreground mb-2 font-medium tracking-wide rtl:tracking-normal">
              <HelpTip text={tip("blackbox.score.improvement")}>
                {msg("auto.features.optimizations.components.overviewtab.3")}
              </HelpTip>
            </p>
            <p
              dir="ltr"
              className={`text-3xl font-mono font-bold tabular-nums ${(displayImprovement ?? 0) >= 0 ? "text-stone-600 dark:text-stone-300" : "text-[var(--danger)]"}`}
            >
              {formatBlackboxDelta(displayImprovement, decimals)}
            </p>
          </TiltCard>
        </FadeIn>
      )}

      {climbEngine !== null && (
        <ClimbPanel
          job={job}
          engine={climbEngine}
          blackbox={blackboxTrajectory}
          source={source}
          replay={replay}
        />
      )}

      {!showClimb && (
        <TrajectoryPanel job={job} blackbox={blackboxTrajectory} source={source} replay={replay} />
      )}

      {showProgression && (
        <FadeIn direction="none" delay={0.1}>
          <Card className="relative overflow-hidden">
            <div
              className="absolute inset-x-0 top-0 h-px bg-gradient-to-l from-transparent via-primary-fill/40 to-transparent"
              aria-hidden="true"
            />
            <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-x-4 gap-y-1">
              <CardTitle className="text-base flex items-center gap-2">
                <TrendUp className="size-4" aria-hidden="true" />
                <HelpTip text={tip("blackbox.score.progression")}>
                  <span className="font-bold tracking-tight">
                    {msg("auto.features.optimizations.components.overviewtab.4")}
                  </span>
                </HelpTip>
              </CardTitle>
              <ScoreChartLegend />
            </CardHeader>
            <CardContent>
              <div className="h-[220px] min-w-0">
                <ScoreChart data={scorePoints} artifact={scoreChartArtifact} decimals={decimals} />
              </div>
            </CardContent>
          </Card>
        </FadeIn>
      )}
    </>
  );
}

// Memoized so unrelated parent state ticks (live elapsed badge, SSE in-place
// patches) don't re-render the whole overview — props are now stable identities
// (memoized job/scorePoints, useCallback'd handlers).
export const OverviewTab = memo(OverviewTabImpl);
