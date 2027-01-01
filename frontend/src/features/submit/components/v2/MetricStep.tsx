"use client";

import * as React from "react";
import { openPaneTab } from "@/features/artifacts";
import {
  githubRepoFile,
  githubRepoTree,
  localFolderFile,
  localFolderTree,
  type GithubFileResponse,
  type GithubTreeResponse,
  type RepoHost,
} from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { useWizardV2 } from "../../hooks/use-unified-wizard";
import { useHardening } from "../../hooks/use-hardening";
import { indexRepoTree, repoFolderName, type RepoSource } from "../../lib/repo-files";
import { metricCommandText } from "../../lib/repo-run";
import { withScorerImports } from "../../lib/scorer-dependencies";
import { metricRepoSource } from "../../lib/metric-repo-source";
import { METRIC_FILE, RUN_FILE, repoIssue, type WizardV2State } from "../../lib/wizard-v2";
import { HardenMetricScreen } from "./HardenMetricScreen";
import { MetricFilesHint } from "./MetricFilesHint";
import { MetricModelField } from "./MetricModelField";
import { RunOverview } from "./RunOverview";
import { StepFrame } from "./StepFrame";
import { WizardScreen } from "./WizardScreen";

// The ascent.toml setting that names the metric; code, so never translated.
const METRIC_ENTRY = "[metric] entry";

/**
 * A source's checkout for the IDE's explorer: its tree now, each file when it is opened.
 *
 * Args:
 *   name: The repository as `owner/name`, or the folder's path; its last part names the explorer's folder.
 *   tree: The source's tree, already requested.
 *   readFile: Reads one file of the source.
 *
 * Returns:
 *   The tree and a reader that fetches each file once.
 */
function repoSource(
  name: string,
  tree: Promise<GithubTreeResponse>,
  readFile: (path: string) => Promise<GithubFileResponse>,
): RepoSource {
  const reads = new Map<string, ReturnType<RepoSource["read"]>>();
  const fetchFile = async (path: string): ReturnType<RepoSource["read"]> => {
    const file = await readFile(path);
    if (file.text !== null) return { text: file.text };
    return { issue: file.binary ? "binary" : file.too_large ? "too_large" : "missing" };
  };
  const index = tree.then((listing) => indexRepoTree(listing.entries));
  // The chat page builds this source before any view reads the tree, so a host 404
  // (a deleted repository) must not surface as an unhandled rejection. Readers still get it.
  index.catch(() => undefined);
  return {
    // A repository run's workspace is run.py and metric.py, nothing else.
    folder: repoFolderName(name, new Set([RUN_FILE, METRIC_FILE])),
    tree: index,
    read: (path) => {
      let read = reads.get(path);
      if (!read) {
        read = fetchFile(path);
        reads.set(path, read);
        read.catch(() => reads.delete(path));
      }
      return read;
    },
  };
}

/** A hosted repository, read from its host at the run's commit (or branch) as the run will clone it. */
function hostRepoSource(repository: string, ref: string, host: RepoHost): RepoSource {
  const files = repoSource(repository, githubRepoTree(repository, ref, host), (path) =>
    githubRepoFile(repository, ref, path, host),
  );
  return { ...files, origin: { kind: "host", host, repository, ref } };
}

/** A folder on this computer, read by the backend's local routes with the run's filter (SKY-1001). */
function localFolderSource(folder: string): RepoSource {
  const files = repoSource(folder.replace(/\/+$/, ""), localFolderTree(folder), (path) =>
    localFolderFile(folder, path),
  );
  return { ...files, origin: { kind: "local", folder } };
}

/** The chat's own repository or folder, in the shape the chat panel reports it. */
export interface ChatRepoFallback {
  provider: RepoHost | "local";
  repository: string | null;
  path: string | null;
  /** The chat's own worktree of `path`; its files are the ones the chat edits. */
  worktreePath?: string | null;
  branch?: string | null;
}

/**
 * Read the files of the setup's repository, for the editors and the chat's Files tab.
 *
 * Args:
 *   repo: The task's repository draft.
 *   fallback: The chat's workspace, read while the setup names no repository.
 *
 * Returns:
 *   The repository's file source, or null when neither names a valid repository.
 */
export function useTaskRepoFiles(
  repo: WizardV2State["task"]["repo"],
  fallback: ChatRepoFallback | null = null,
): RepoSource | null {
  const repoDraft = !repoIssue(repo) ? repo : null;
  const source = metricRepoSource(repoDraft);
  const chatFolder = !source && fallback?.provider === "local" ? (fallback.worktreePath ?? fallback.path ?? "") : "";
  const chatRepo = !source && fallback && fallback.provider !== "local" ? fallback : null;
  const localPath = source?.kind === "local" ? source.folder : chatFolder;
  const repoName = source?.kind === "host" ? source.repository : (chatRepo?.repository ?? "");
  const repoRef = source?.kind === "host" ? source.ref : (chatRepo?.branch ?? "");
  const repoHost: RepoHost =
    source?.kind === "host" ? source.host : chatRepo && chatRepo.provider !== "local" ? chatRepo.provider : "github";
  return React.useMemo(
    () =>
      localPath
        ? localFolderSource(localPath)
        : repoName
          ? hostRepoSource(repoName, repoRef, repoHost)
          : null,
    [localPath, repoName, repoRef, repoHost],
  );
}

/**
 * Step 4. First the code: the agent in the chat writes run.py and metric.py,
 * and the user reads and edits them in the chat's Changes tab. Then hardening, where an attacker model tries to game the metric. Then
 * the overview, which holds Run, so the run button never covers the editors.
 */
export function MetricStep({
  page,
  onBack,
  pane = false,
}: {
  page: number;
  onBack: () => void;
  /** The wizard sits in a chat's pane, whose host opens the Files tab; /submit has no pane. */
  pane?: boolean;
}) {
  const { state, patchWorkspace, guided, metricCommand } = useWizardV2();
  const { workspace } = state;

  const setMetricCode = React.useCallback(
    (code: string) => patchWorkspace({ metricCode: code }),
    [patchWorkspace],
  );

  const onStep = state.step === "metric";
  // One job for the hardening screen and the overview's line about it. Hardening
  // attacks a Python metric, so a command metric has none (SKY-770).
  const hardening = useHardening(onStep && page >= 1 && !metricCommand);

  // The sandbox still injects `llm` for old scorers; making the import
  // explicit as the user leaves the code keeps it honest about what it calls.
  const metricCode = workspace.metricCode;
  React.useEffect(() => {
    if (page === 0) return;
    const code = withScorerImports(metricCode);
    if (code !== metricCode) setMetricCode(code);
  }, [page, metricCode, setMetricCode]);

  // The section name is code: isolated LTR, so RTL text does not flip its brackets.
  const [commandBefore, commandAfter = ""] = msg("submit.v2.metric.command").split("{entry}");

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* The overview is its own card; the other two screens share the step frame. Hidden
          screens stay mounted, so the frame only hides. */}
      <div className={page === 2 ? "hidden" : "flex min-h-0 flex-1 flex-col"}>
        <StepFrame title={msg(page === 1 ? "submit.v2.harden.title" : "submit.v2.metric.title")}>
          <WizardScreen active={page === 0} className="flex flex-col overflow-clip">
            {/* A contract that names a metric command needs no metric.py (SKY-770). */}
            {metricCommand && (
              <div className="shrink-0 border-b border-border/60 px-4 py-2 text-sm text-muted-foreground">
                <p>
                  {commandBefore}
                  <bdi className="font-mono text-foreground" dir="ltr">
                    {METRIC_ENTRY}
                  </bdi>
                  {commandAfter}{" "}
                  <bdi className="break-all font-mono text-foreground" dir="ltr">
                    {metricCommandText(metricCommand)}
                  </bdi>
                </p>
                {workspace.metricCode.trim() && (
                  <p>{msg("submit.v2.metric.command_ignores_code")}</p>
                )}
              </div>
            )}
            <MetricFilesHint
              onOpenFiles={
                pane ? () => openPaneTab({ kind: "changes", ref: null, preview: false }) : undefined
              }
            />
            <MetricModelField />
          </WizardScreen>
          <WizardScreen active={page === 1} className="overflow-y-auto px-4 py-5 sm:px-6 sm:py-6">
            {metricCommand ? (
              <p className="text-sm text-muted-foreground">
                {msg("submit.v2.metric.command_no_hardening")}
              </p>
            ) : (
              <HardenMetricScreen
                active={onStep && page === 1}
                guided={guided}
                onBack={onBack}
                hardening={hardening}
                reflectionModel={state.optimizer.reflectionModel ?? null}
              />
            )}
          </WizardScreen>
        </StepFrame>
      </div>
      <WizardScreen active={page === 2} className="flex flex-col overflow-hidden">
        <RunOverview
          state={state}
          guided={guided}
          hardening={metricCommand ? null : hardening.job}
        />
      </WizardScreen>
    </div>
  );
}
