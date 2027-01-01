"use client";

import { useEffect, useMemo, useState } from "react";
import { motion, useReducedMotion } from "motion/react";
import { CaretDown, GitDiff, Hash } from "@/shared/ui/icons";
import { TooltipBody, TooltipButton } from "@/shared/ui/tooltip-button";
import {
  getReplayTreeDiff,
  type ReplayFileChange,
  type ReplayStep,
  type ReplayTreeDiff,
} from "@/shared/lib/api";
import type { ApiSource } from "@/shared/lib/api-route";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { ChangeCounts, DiffView } from "@/shared/ui/repo-files/repo-files";
import { countChanges, fullDiffRows, numberRows } from "@/shared/ui/repo-files/diff-rows";
import { MessageMarkdown } from "@/shared/ui/agent/message-markdown";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Skeleton } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useWait } from "@/shared/hooks/use-wait";
import { shortTreeId, stepCategory } from "../lib/replay";

const EASE_OUT = [0.16, 1, 0.3, 1] as const;

const PRE_CLASS =
  "max-h-[26rem] overflow-auto whitespace-pre-wrap break-words font-mono text-[0.8125rem] leading-relaxed";

const NO_LINKS = () => false;

/** A label above a block of the detail. */
function Label({ children }: { children: React.ReactNode }) {
  return <p className="mb-1.5 text-xs font-medium text-muted-foreground">{children}</p>;
}

/** A terminal block: the command line, then its output, which unrolls from the top. */
function TerminalBlock({ command, output, exitCode }: { command: string | null; output: string | null; exitCode: number | null }) {
  const reduce = useReducedMotion();
  return (
    <div className="overflow-hidden rounded-lg border border-border/60 bg-[color-mix(in_oklch,var(--foreground)_4%,var(--background))]">
      <div className="flex items-center gap-2 border-b border-border/50 px-3 py-2">
        {command != null && (
          <code className="min-w-0 flex-1 truncate font-mono text-[0.8125rem] text-foreground" dir="ltr" title={command}>
            <span className="select-none text-muted-foreground">$ </span>
            {command}
          </code>
        )}
        {exitCode != null && (
          <span
            className={cn(
              "ms-auto shrink-0 rounded-md px-1.5 py-0.5 text-[0.6875rem] font-medium tabular-nums",
              exitCode === 0
                ? "bg-[var(--success-dim)] text-[var(--success)]"
                : "bg-[var(--danger-dim)] text-[var(--danger)]",
            )}
          >
            {formatMsg("replay.exit_code", { code: String(exitCode) })}
          </span>
        )}
      </div>
      {output != null && (
        <motion.pre
          className={cn(PRE_CLASS, "px-3 py-2.5 text-foreground/85")}
          dir="ltr"
          initial={reduce ? { opacity: 0 } : { clipPath: "inset(0 0 100% 0)" }}
          animate={reduce ? { opacity: 1 } : { clipPath: "inset(0 0 0% 0)" }}
          transition={{ duration: reduce ? 0.15 : 0.38, ease: EASE_OUT, delay: reduce ? 0 : 0.06 }}
        >
          {output}
        </motion.pre>
      )}
    </div>
  );
}

/** One changed file: a header row that opens the file's diff. */
function FileRow({ file, open, onToggle }: { file: ReplayFileChange; open: boolean; onToggle: () => void }) {
  const before = file.before ?? "";
  const after = file.after ?? "";
  const rows = useMemo(() => numberRows(fullDiffRows(before, after)), [before, after]);
  const counts = useMemo(() => countChanges(rows), [rows]);
  const showable = !file.binary && (file.before != null || file.after != null);
  return (
    <li className="border-b border-border/50 last:border-b-0">
      <button
        type="button"
        onClick={onToggle}
        disabled={!showable}
        aria-expanded={showable ? open : undefined}
        className="flex w-full items-center gap-2 px-3 py-2 text-start text-xs transition-colors hover:bg-muted/40 disabled:cursor-default disabled:hover:bg-transparent"
      >
        <CaretDown
          className={cn(
            "size-3 shrink-0 text-muted-foreground transition-transform duration-200 ease-out",
            !open && "-rotate-90 rtl:rotate-90",
            !showable && "invisible",
          )}
          aria-hidden="true"
        />
        <span
          className={cn(
            "shrink-0 rounded px-1.5 py-px text-[0.625rem] font-medium",
            file.status === "added" && "bg-[var(--diff-added-tint)] text-[var(--diff-added)]",
            file.status === "removed" && "bg-[var(--diff-removed-tint)] text-[var(--diff-removed)]",
            file.status === "modified" && "bg-muted text-muted-foreground",
          )}
        >
          {msg(`replay.files.${file.status}`)}
        </span>
        <code className="min-w-0 flex-1 truncate font-mono text-foreground" dir="ltr" title={file.path}>
          {file.path}
        </code>
        {file.binary ? (
          <span className="shrink-0 text-muted-foreground">{msg("replay.files.binary")}</span>
        ) : (
          <ChangeCounts added={counts.added} removed={counts.removed} />
        )}
      </button>
      {open && showable && (
        <div className="border-t border-border/50">
          <DiffView path={file.path} rows={rows} before={before} after={after} className="max-h-[28rem]" />
        </div>
      )}
    </li>
  );
}

const FILES_LAYOUT_KEY = "replay-files";
// One small edit with its context lines; the real length is not known before the load.
const DIFF_WIDTHS = ["38%", "62%", "54%", "70%", "46%", "58%", "32%"];

/** The bones of `FileRow`s: the first one is open, as in the loaded list. */
function FileRowsSkeleton() {
  const rows = useSkeletonRows(FILES_LAYOUT_KEY, 34, 2);
  return (
    <SkeletonStatus label={msg("replay.files.loading")}>
      {rows > 0 && (
        <ul className="overflow-hidden rounded-lg border border-border/60">
          {Array.from({ length: rows }, (_, row) => (
            <li key={row} className="border-b border-border/50 last:border-b-0">
              <div className="flex items-center gap-2 px-3 py-2 text-xs any-pointer-coarse:min-h-[44px]">
                <Skeleton width={12} height={12} containerClassName="shrink-0 leading-none" />
                <Skeleton width={48} height={17} containerClassName="shrink-0 leading-none" />
                <Skeleton width={row % 2 ? "45%" : "60%"} containerClassName="min-w-0 flex-1" />
                <Skeleton width={36} containerClassName="shrink-0" />
              </div>
              {row === 0 && (
                <div className="border-t border-border/50">
                  <div className="rounded-lg border border-border/50 bg-muted/30 px-3 py-2 font-mono text-[0.8125rem] leading-relaxed">
                    {DIFF_WIDTHS.map((width) => (
                      <Skeleton key={width} width={width} />
                    ))}
                  </div>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </SkeletonStatus>
  );
}

/**
 * The files a step changed. The diff loads when the step shows, and the
 * cache keeps it, so autoplay does not load a tree pair twice.
 */
function FileChanges({
  optimizationId,
  base,
  head,
  source,
  cache,
}: {
  optimizationId: string;
  base: string;
  head: string;
  source?: ApiSource;
  cache: Map<string, ReplayTreeDiff>;
}) {
  const key = `${base}:${head}`;
  const [loaded, setLoaded] = useState<{ key: string; diff: ReplayTreeDiff | null; failed: boolean } | null>(() => {
    const hit = cache.get(key);
    return hit ? { key, diff: hit, failed: false } : null;
  });
  const [openPath, setOpenPath] = useState<string | null | undefined>(undefined);

  useEffect(() => {
    let live = true;
    if (cache.has(key)) return;
    getReplayTreeDiff(optimizationId, base, head, source)
      .then((diff) => {
        cache.set(key, diff);
        if (live) setLoaded({ key, diff, failed: false });
      })
      .catch(() => {
        if (live) setLoaded({ key, diff: null, failed: true });
      });
    return () => {
      live = false;
    };
  }, [base, cache, head, key, optimizationId, source]);

  // A pair that is already in the cache starts no load, so it is read from there.
  const hit = cache.get(key);
  const current =
    loaded?.key === key ? loaded : hit ? { key, diff: hit, failed: false } : null;
  const diff = current?.diff ?? null;
  const wait = useWait({
    key: "replay-files",
    active: current === null,
    subject: key,
    failed: current?.failed,
  });
  useRememberedCount(FILES_LAYOUT_KEY, diff ? diff.files.length : null);
  // The first file opens by itself until the user picks one.
  const shownPath = openPath === undefined ? (diff?.files[0]?.path ?? null) : openPath;

  return (
    <div>
      <Label>
        <span className="flex items-center gap-1.5">
          <GitDiff className="size-3.5" aria-hidden="true" />
          {msg("replay.files.title")}
          <TooltipButton
            side="top"
            tooltip={
              <TooltipBody
                title={msg("replay.files.snapshots")}
                detail={
                  <span className="flex flex-col gap-1">
                    {msg("replay.files.snapshots.explain")}
                    <code className="font-mono text-foreground/80" dir="ltr">
                      {shortTreeId(base)} → {shortTreeId(head)}
                    </code>
                  </span>
                }
              />
            }
          >
            <span
              tabIndex={0}
              className="ms-auto inline-flex size-5 cursor-default items-center justify-center rounded-soft text-muted-foreground/70 transition-colors hover:bg-muted hover:text-foreground"
              aria-label={`${msg("replay.files.snapshots")}: ${shortTreeId(base)} → ${shortTreeId(head)}`}
            >
              <Hash className="size-3.5" aria-hidden="true" />
            </span>
          </TooltipButton>
        </span>
      </Label>
      {current === null && (
        <div className="relative">
          <FileRowsSkeleton />
          <WaitProgress floating wait={wait} label={msg("replay.files.loading")} />
        </div>
      )}
      {current?.failed && <p className="text-xs text-destructive">{msg("replay.files.failed")}</p>}
      {diff !== null && (
        <>
          {diff.files.length > 0 && (
            <ul className="overflow-hidden rounded-lg border border-border/60">
              {diff.files.map((file) => (
                <FileRow
                  key={file.path}
                  file={file}
                  open={shownPath === file.path}
                  onToggle={() => setOpenPath(shownPath === file.path ? null : file.path)}
                />
              ))}
            </ul>
          )}
          {diff.files_omitted > 0 && (
            <p className="mt-1.5 text-xs text-muted-foreground">
              {formatMsg("replay.files.omitted", { count: diff.files_omitted })}
            </p>
          )}
          {diff.partial && <p className="mt-1.5 text-xs text-muted-foreground">{msg("replay.files.partial")}</p>}
        </>
      )}
    </div>
  );
}

/**
 * The body of one replay step, laid out by what the step did: a terminal for
 * a command, prose for model reasoning, and the changed files when the step's
 * tree differs from the one before.
 */
export function ReplayStepDetail({
  step,
  base,
  optimizationId,
  source,
  diffCache,
}: {
  step: ReplayStep;
  /** The tree to compare with, or null when the step changed no files. */
  base: string | null;
  optimizationId: string;
  source?: ApiSource;
  diffCache: Map<string, ReplayTreeDiff>;
}) {
  const category = stepCategory(step);
  const empty = step.command == null && step.output == null && step.response == null;
  return (
    <div className="space-y-4">
      {category === "command" && (step.command != null || step.output != null) && (
        <TerminalBlock command={step.command} output={step.output} exitCode={step.exit_code} />
      )}
      {category === "call" && step.output != null && (
        <div>
          <Label>{msg("replay.output")}</Label>
          <pre className={cn(PRE_CLASS, "rounded-lg border border-border/50 bg-muted/30 p-3 text-foreground/85")} dir="ltr">
            {step.output}
          </pre>
        </div>
      )}
      {step.response != null && (
        <div>
          {category !== "model" && <Label>{msg("replay.reasoning")}</Label>}
          {/* Links stay text: a run's model can write any URL. */}
          <MessageMarkdown content={step.response} allowLink={NO_LINKS} className="max-w-[72ch] text-sm" />
        </div>
      )}
      {base !== null && step.tree_id !== null && (
        <FileChanges
          optimizationId={optimizationId}
          base={base}
          head={step.tree_id}
          source={source}
          cache={diffCache}
        />
      )}
      {empty && base === null && !step.truncated && (
        <p className="text-xs italic text-muted-foreground/70">{msg("replay.no_body")}</p>
      )}
      {step.truncated && <p className="text-xs text-muted-foreground">{msg("replay.truncated")}</p>}
    </div>
  );
}
