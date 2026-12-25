import { useEffect, useState } from "react";

import { githubRepoFile, localFolderFile } from "@/shared/lib/api";

import { metricRepoSource } from "../lib/metric-repo-source";
import { repoBaseText } from "../lib/repo-run";
import { METRIC_FILE, repoIssue, type RepoDraft } from "../lib/wizard-v2";

const ASCENT_TOML = "ascent.toml";
const READ_DELAY_MS = 300;
const RETRY_DELAY_MS = 5_000;

/** The setup files a repository already has, for one repository at one ref. */
export interface RepoSetupFiles {
  /** Names the repository and ref the files came from. */
  key: string;
  /** The ascent.toml text, "" when there is none, or undefined when it could not be read. */
  contract: string | undefined;
  /** The metric.py text, "" when it has none that can be read, or undefined when the read failed. */
  metric: string | undefined;
}

/**
 * Read the ascent.toml and metric.py that the setup's repository already has.
 *
 * Args:
 *   repo: The task's repository draft.
 *
 * Returns:
 *   The files of the current repository, or null while there is no valid
 *   repository or its files are still loading. A failed read runs again, each
 *   time after a longer wait.
 */
export function useRepoSetupFiles(repo: RepoDraft): RepoSetupFiles | null {
  const source = metricRepoSource(repoIssue(repo) ? null : repo);
  const key = source ? JSON.stringify(source) : "";
  const [files, setFiles] = useState<RepoSetupFiles | null>(null);

  useEffect(() => {
    if (!key) return;
    const from = JSON.parse(key) as NonNullable<ReturnType<typeof metricRepoSource>>;
    let live = true;
    const read = (path: string) =>
      (from.kind === "local"
        ? localFolderFile(from.folder, path)
        : githubRepoFile(from.repository, from.ref, path, from.host)
      )
        .then((file) =>
          file.text !== null
            ? { text: file.text }
            : { issue: file.missing ? "missing" : "unreadable" },
        )
        .catch(() => null);
    let timer: ReturnType<typeof setTimeout>;
    const load = (retryDelay: number) => {
      void Promise.all([read(ASCENT_TOML), read(METRIC_FILE)]).then(([contract, metric]) => {
        if (!live) return;
        setFiles({
          key,
          contract: repoBaseText(ASCENT_TOML, contract),
          metric: metric ? repoBaseText(METRIC_FILE, metric) : undefined,
        });
        if (!contract || !metric) timer = setTimeout(() => load(retryDelay * 2), retryDelay);
      });
    };
    timer = setTimeout(() => load(RETRY_DELAY_MS), READ_DELAY_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [key]);

  return key && files?.key === key ? files : null;
}
