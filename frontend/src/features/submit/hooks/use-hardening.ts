"use client";

import * as React from "react";
import { toast } from "react-toastify";
import {
  createHardeningJob,
  decideHardeningFix,
  getHardeningJob,
  getLatestHardeningJob,
  retryHardeningJob,
  setHardeningExploitVerdict,
  stopHardeningJob,
} from "@/shared/lib/api";
import { msg, type MessageKey } from "@/shared/lib/messages";
import type { BlackboxScorer, BlackboxTarget, CatalogModel, ModelConfig } from "@/shared/types/api";
import type { CreateHardeningJobRequest, HardeningJob, HardeningStatus } from "@/shared/types/hardening";
import { WIZARD_HARDENING_KEY, keepSessionValue, readSessionValue } from "../lib/session-state";
import { hardeningCli, hardeningScorer } from "../lib/repo-run";
import { withoutCliFields, type MetricCli } from "../lib/run-cli";
import { METRIC_FILE, isLocalRepo, repoIssue, type RepoDraft } from "../lib/wizard-v2";
import { useWizardV2 } from "./use-unified-wizard";

const POLL_MS = 4000;
// A longer gap between two reads hides when a status changed.
const SEEN_GAP_MS = 3 * POLL_MS;
// Only the worker moves a job out of these; every other status waits on the user or is final.
const POLLED: ReadonlySet<HardeningStatus> = new Set(["preflight", "running"]);

/**
 * The default attacker and judge. A managed reflection model serves as is.
 * Any other reflection model (BYOK) falls back to the catalog default, since a
 * hardening job bills managed usage.
 */
export function hardeningDefaultModel(
  reflection: ModelConfig | null | undefined,
  models: CatalogModel[],
): string {
  const name = reflection?.name.trim() ?? "";
  const source = reflection?.token_source;
  if (name && (!source || source === "managed")) return name;
  return models.find((m) => m.is_default)?.value ?? models[0]?.value ?? "";
}

export type HardeningSettings = Omit<
  CreateHardeningJobRequest,
  "draft_id" | "target" | "binding_id" | "scorer" | "metric_model"
>;

/** The error key a start throws when the setup has no scorer yet. */
const HARDENING_NO_SCORER = "submit.v2.harden.no_scorer";

/**
 * The run submit's repository target (see repo-run.ts), without secrets: the
 * job row keeps the target as sent, so it never takes a secret value.
 *
 * Args:
 *   repo: The wizard's repository draft, or none for a setup without a repository.
 *
 * Returns:
 *   The target, or null when the setup has no repository. A folder source
 *   sends the folder's path, as the run submit does.
 *
 * Throws:
 *   Error: Its message is the draft's issue key when the repository is not
 *   valid; a job without its target would harden the wrong metric.
 */
export function hardeningTarget(repo: RepoDraft | null | undefined): BlackboxTarget | null {
  if (!repo) return null;
  const issue = repoIssue(repo);
  if (issue) throw new Error(issue);
  const editablePaths = repo.editablePaths.map((path) => path.trim()).filter(Boolean);
  const setupCommand = repo.setupCommand.trim() || null;
  // A folder job stages the folder as a folder run does (SKY-1002).
  if (isLocalRepo(repo)) {
    return {
      kind: "repo",
      repo: { provider: "local", path: (repo.localPath ?? "").trim(), editable_paths: editablePaths },
      setup_command: setupCommand,
    };
  }
  return {
    kind: "repo",
    repo: {
      provider: "github",
      repository: repo.repository.trim(),
      branch: repo.branch.trim() || null,
      commit: repo.commit.trim() || null,
      editable_paths: editablePaths,
      ...(repo.createdBySkynet ? { created_by_skynet: true } : {}),
    },
    setup_command: setupCommand,
  };
}

export interface HardeningState {
  job: HardeningJob | null;
  /** When the job's status began (`Date.now()`); null when no read saw the change. */
  since: number | null;
  /** The reads saw the start and the end of the status before this one, so its time is right. */
  timed: boolean;
  /** The first read of the draft's newest job is still out. */
  loading: boolean;
  /** That first read failed, so its time teaches nothing. */
  loadFailed?: boolean;
  /** A user action is out; its buttons hold still. */
  busy: boolean;
  /** The setup has a scorer, so a job can start; without one the runner cannot score. */
  hasScorer: boolean;
  /** The user's CLI that answers the metric, the attackers and the judge; none on an API run. */
  cli?: MetricCli | null;
  start: (settings: HardeningSettings) => Promise<void>;
  verdict: (exploitId: string, confirmed: boolean) => Promise<void>;
  /** Approve puts the fix in metric.py; a reject with a note asks for a new draft. */
  decideFix: (approve: boolean, note?: string) => Promise<void>;
  /** End a job that waits for the user as a clean stop. */
  stop: () => Promise<void>;
  retry: () => Promise<void>;
}

const HUNK_HEADER = /^@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@/;

interface FixHunk {
  start: number;
  old: string[];
  next: string[];
}

/** The metric.py hunks of a fix diff; null when it has none. */
function fixHunks(diff: string): FixHunk[] | null {
  const lines = diff.replace(/\r\n/g, "\n").split("\n");
  while (lines.length && lines.at(-1) === "") lines.pop();
  const hunks: FixHunk[] = [];
  let take = true;
  let hunk: FixHunk | null = null;
  for (const [i, line] of lines.entries()) {
    if (line.startsWith("diff --git ") || (line.startsWith("--- ") && lines[i + 1]?.startsWith("+++ "))) {
      hunk = null;
      continue;
    }
    if (line.startsWith("+++ ")) {
      const path = line.slice(4).replace(/\t.*$/, "").trim();
      take = path === METRIC_FILE || path.endsWith(`/${METRIC_FILE}`);
      hunk = null;
      continue;
    }
    const header = HUNK_HEADER.exec(line);
    if (header) {
      hunk = { start: Number(header[1]), old: [], next: [] };
      if (take) hunks.push(hunk);
      continue;
    }
    if (!hunk) continue;
    const tag = line[0];
    const body = line.slice(1);
    // A model often drops the space in front of a blank context line.
    if (tag === " " || line === "") {
      hunk.old.push(body);
      hunk.next.push(body);
    } else if (tag === "-") hunk.old.push(body);
    else if (tag === "+") hunk.next.push(body);
    else if (tag !== "\\") hunk = null;
  }
  return hunks.length ? hunks : null;
}

function blockAt(lines: string[], block: string[], at: number): boolean {
  return at >= 0 && at + block.length <= lines.length && block.every((line, i) => lines[at + i] === line);
}

/**
 * Apply the approved fix to the editor's metric.py. A model writes the diff,
 * so its line numbers may be off: each hunk goes where its old lines are, at
 * the stated line first, then at the first match after the hunk before it.
 *
 * Args:
 *   code: metric.py as the editor holds it.
 *   diff: The fix as a unified diff; only its metric.py hunks count.
 *
 * Returns:
 *   The fixed code, or null when the diff has no metric.py hunk or a hunk does not match the code.
 */
export function applyMetricFix(code: string, diff: string): string | null {
  const hunks = fixHunks(diff);
  if (!hunks) return null;
  const lines = code.split("\n");
  let cursor = 0;
  for (const hunk of hunks) {
    let at = -1;
    if (!hunk.old.length) {
      at = Math.min(Math.max(hunk.start, cursor), lines.length);
    } else if (hunk.start - 1 >= cursor && blockAt(lines, hunk.old, hunk.start - 1)) {
      at = hunk.start - 1;
    } else {
      for (let i = cursor; i + hunk.old.length <= lines.length && at < 0; i++) {
        if (blockAt(lines, hunk.old, i)) at = i;
      }
      if (at < 0) return null;
    }
    lines.splice(at, hunk.old.length, ...hunk.next);
    cursor = at + hunk.next.length;
  }
  return lines.join("\n");
}

/**
 * The toast text for a failed hardening action. The budget session and the
 * repository draft throw i18n keys, not text.
 *
 * Args:
 *   err: What the action threw.
 *
 * Returns:
 *   The message to show, or null for an aborted request, which shows nothing.
 */
export function hardeningErrorText(err: unknown): string | null {
  if (err instanceof Error && err.name === "AbortError") return null;
  if (!(err instanceof Error) || !err.message) return msg("errors.generic");
  const { message } = err;
  return message.startsWith("budget.") ||
    message.startsWith("submit.v2.repo.issue.") ||
    message === HARDENING_NO_SCORER
    ? msg(message as MessageKey)
    : message;
}

/**
 * Create the draft's hardening job for the wizard's repository, scorer and budget.
 *
 * Args:
 *   settings: The rounds, cap, models and view the user picked.
 *   draftId: The setup draft the job belongs to.
 *   repo: The wizard's repository draft, or none.
 *   scorer: The run's scorer with its metric model (`hardeningScorer`), or null while the setup has none.
 *   ensureBudget: Opens or reuses the wizard's execution budget.
 *   create: Sends the create request.
 *   cli: The user's CLI that answers the job (`hardeningCli`), or null on an API run.
 *
 * Returns:
 *   The new job.
 *
 * Throws:
 *   Error: The no-scorer key or the repository issue key before any budget or
 *   job exists, or the budget or request error.
 */
export async function requestHardeningJob(
  settings: HardeningSettings,
  draftId: string,
  repo: RepoDraft | null | undefined,
  scorer: BlackboxScorer | null,
  ensureBudget: () => Promise<{ id: string }>,
  create: (body: CreateHardeningJobRequest) => Promise<HardeningJob> = createHardeningJob,
  cli: MetricCli | null = null,
): Promise<HardeningJob> {
  // A job without a scorer fails on the worker with `hardening.no_scorer`.
  if (!scorer) throw new Error(HARDENING_NO_SCORER);
  const target = hardeningTarget(repo);
  const budget = await ensureBudget();
  return create({
    ...settings,
    draft_id: draftId,
    target,
    binding_id: budget.id,
    scorer,
    ...(cli && { metric_model: { source: "cli", ...cli } }),
  });
}

// The setup has no server-side draft id yet, so it keeps one beside its
// answers. A reload finds its job again; a new setup starts a new draft.
function draftId(): string {
  const kept = readSessionValue(WIZARD_HARDENING_KEY);
  if (kept) return kept;
  const id = crypto.randomUUID();
  keepSessionValue(WIZARD_HARDENING_KEY, id);
  return id;
}

/**
 * The setup draft's metric-hardening job: read once, polled while the
 * worker owns it, and changed by the user's verdicts and fix decisions.
 *
 * Args:
 *   active: The hardening screen is on view; polling runs only then.
 *
 * Returns:
 *   The job and its actions.
 */
export function useHardening(active: boolean): HardeningState {
  const [held, setHeld] = React.useState<Pick<HardeningState, "job" | "since" | "timed">>({
    job: null,
    since: null,
    timed: false,
  });
  const { job, since, timed } = held;
  const lastRead = React.useRef(0);
  /** Show a newer read of the job. `seen` says that a new status began just now. */
  const setJob = React.useCallback((next: HardeningJob | null, seen: boolean) => {
    const now = Date.now();
    lastRead.current = now;
    setHeld((old) =>
      old.job?.id === next?.id && old.job?.status === next?.status
        ? { ...old, job: next }
        : { job: next, since: seen ? now : null, timed: seen && old.since !== null },
    );
  }, []);
  const [loaded, setLoaded] = React.useState(false);
  const [loadFailed, setLoadFailed] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const draft = React.useRef<string | null>(null);
  const { state, ensureBudget, patchWorkspace, runSource } = useWizardV2();
  const repo = state.task.repo;
  const { workspace } = state;
  // The user's CLIs are on this Mac, so the hardening of a hosted run uses none.
  const optimizer = React.useMemo(
    () =>
      runSource === "hosted"
        ? { ...state.optimizer, proposer: withoutCliFields(state.optimizer.proposer) }
        : state.optimizer,
    [state.optimizer, runSource],
  );
  const metricCode = workspace.metricCode;
  const scorer = React.useMemo(() => hardeningScorer({ workspace, optimizer }), [workspace, optimizer]);
  const cli = React.useMemo(() => hardeningCli({ workspace, optimizer }), [workspace, optimizer]);

  React.useEffect(() => {
    if (!active || loaded) return;
    const ctrl = new AbortController();
    draft.current ??= draftId();
    getLatestHardeningJob(draft.current, ctrl.signal)
      .then((latest) => setJob(latest, false))
      .catch(() => {
        if (!ctrl.signal.aborted) setLoadFailed(true);
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoaded(true);
      });
    return () => ctrl.abort();
  }, [active, loaded, setJob]);

  const jobId = job?.id ?? null;
  const polled = job !== null && POLLED.has(job.status);
  React.useEffect(() => {
    if (!active || !jobId || !polled) return;
    const ctrl = new AbortController();
    // The next read waits for the last one, so a slow answer never lands after a newer one.
    let timer = 0;
    const poll = () => {
      timer = window.setTimeout(() => {
        getHardeningJob(jobId, ctrl.signal)
          .then((next) => {
            if (!ctrl.signal.aborted) setJob(next, Date.now() - lastRead.current <= SEEN_GAP_MS);
          })
          .catch(() => {})
          .finally(() => {
            if (!ctrl.signal.aborted) poll();
          });
      }, POLL_MS);
    };
    poll();
    return () => {
      window.clearTimeout(timer);
      ctrl.abort();
    };
  }, [active, jobId, polled, setJob]);

  const act = React.useCallback(
    async (call: () => Promise<HardeningJob>): Promise<boolean> => {
      setBusy(true);
      try {
        setJob(await call(), true);
        return true;
      } catch (err) {
        const text = hardeningErrorText(err);
        if (text !== null) toast.error(text);
        return false;
      } finally {
        setBusy(false);
      }
    },
    [setJob],
  );

  const start = React.useCallback(
    async (settings: HardeningSettings) => {
      draft.current ??= draftId();
      const id = draft.current;
      await act(() =>
        requestHardeningJob(settings, id, repo, scorer, ensureBudget, async (body) => {
          try {
            return await createHardeningJob(body);
          } catch (err) {
            // The draft may already hold a job that the first read missed; show it.
            const latest = await getLatestHardeningJob(id).catch(() => null);
            if (latest) setJob(latest, false);
            throw err;
          }
        }, cli),
      );
    },
    [act, cli, ensureBudget, repo, scorer, setJob],
  );
  const verdict = React.useCallback(
    async (exploitId: string, confirmed: boolean) => {
      if (jobId) await act(() => setHardeningExploitVerdict(jobId, exploitId, confirmed));
    },
    [act, jobId],
  );
  const fixDiff = job?.rounds_detail.at(-1)?.fix?.diff ?? "";
  const decideFix = React.useCallback(
    async (approve: boolean, note?: string) => {
      if (!jobId) return;
      const decided = await act(() => decideHardeningFix(jobId, approve, note));
      if (!decided || !approve) return;
      // The server scores the later rounds with the fix; the editor gets it
      // here, so the run starts from the hardened metric (SKY-450).
      const fixed = applyMetricFix(metricCode, fixDiff);
      if (fixed === null) toast.error(msg("submit.v2.harden.fix.not_applied"));
      else if (fixed !== metricCode) patchWorkspace({ metricCode: fixed });
    },
    [act, fixDiff, jobId, metricCode, patchWorkspace],
  );
  const stop = React.useCallback(
    async () => {
      if (jobId) await act(() => stopHardeningJob(jobId));
    },
    [act, jobId],
  );
  const retry = React.useCallback(
    async () => {
      if (jobId) await act(() => retryHardeningJob(jobId));
    },
    [act, jobId],
  );

  return {
    job,
    since,
    timed,
    loading: active && !loaded,
    loadFailed,
    busy,
    hasScorer: scorer !== null,
    cli,
    start,
    verdict,
    decideFix,
    stop,
    retry,
  };
}
