"use client";

import * as React from "react";

import { Caret, Counts, DiffView, FileGlyph, PathLabel } from "@/features/submit/diff";
import { EmptyState } from "@/shared/ui/empty-state";
import { CheckCircle, Rows } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import { IconAction } from "@/shared/ui/repo-item";
import { Bone } from "@/shared/ui/skeleton";
import { linkedLines, linkedPath, type PullTarget } from "@/shared/lib/pull-links";
import { cn } from "@/shared/lib/utils";
import { fullFile } from "../lib/full-file";
import { text } from "../text";
import type { DraftComment, PullActions, PullDetail, PullFile, PullThread } from "../types";
import { Thread, type TalkActions } from "./PullActivity";

type DiffTarget = Extract<PullTarget, { kind: "diff" }>;

interface CodeProps extends TalkActions {
  detail: PullDetail;
  /** The file and the lines that the link names. */
  target: DiffTarget | null;
  /** Show only this commit. One that is not in the pull request shows all commits. */
  commit: string | null;
  onAllCommits: () => void;
  drafts: DraftComment[];
  setDrafts: (next: DraftComment[]) => void;
  /** Absent: this browser may not change the pull request, so it marks and writes nothing. */
  onViewed?: (path: string, viewed: boolean) => void;
  actions: Pick<PullActions, "loadLines" | "fullTexts" | "commitFiles" | "reload">;
}

/** Asks the host for the lines of one file that the answer left out. */
function WithheldLines({ path, load }: { path: string; load: PullActions["loadLines"] }) {
  const [state, setState] = React.useState<"idle" | "loading" | "failed" | "none">("idle");
  if (state === "loading")
    return (
      <LoadingState
        name="pull-request-file"
        skeleton={
          <div className="flex flex-col gap-2 px-4 py-3">
            <Bone className="h-3 w-64 max-w-full" />
            <Bone className="h-3 w-48" />
          </div>
        }
      />
    );
  return (
    <div className="flex flex-wrap items-center gap-2 px-4 py-2 text-xs text-muted-foreground">
      <p>{text(state === "failed" ? "lines_failed" : state === "none" ? "no_lines" : "withheld")}</p>
      {state !== "none" && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="max-lg:min-h-11"
          onClick={() => {
            setState("loading");
            load(path).then(
              (found) => setState(found ? "idle" : "none"),
              () => setState("failed"),
            );
          }}
        >
          {text(state === "failed" ? "retry" : "load_lines")}
        </Button>
      )}
    </div>
  );
}

/** The path of the file that the link names, among these files. */
function useLinkedFile(target: DiffTarget | null, files: readonly PullFile[]): string | null {
  const [found, setFound] = React.useState<{ target: DiffTarget; path: string | null } | null>(null);
  const paths = files.map(({ path }) => path).join("\n");
  React.useEffect(() => {
    if (!target) return;
    let gone = false;
    void linkedPath(target.digest, paths.split("\n")).then(
      (path) => !gone && setFound({ target, path }),
    );
    return () => {
      gone = true;
    };
  }, [target, paths]);
  return found && found.target === target ? found.path : null;
}

/** The files of one commit. Their lines are of an old time, so they take no comment and no mark. */
function CommitCode({
  sha,
  title,
  detail,
  onAllCommits,
  ...props
}: Omit<CodeProps, "commit"> & { sha: string; title: string }) {
  const [files, setFiles] = React.useState<PullFile[] | "failed" | null>(null);
  const [turn, setTurn] = React.useState(0);
  const read = React.useRef(props.actions.commitFiles);
  React.useEffect(() => {
    let gone = false;
    setFiles(null);
    read.current(sha).then(
      (next) => !gone && setFiles(next),
      () => !gone && setFiles("failed"),
    );
    return () => {
      gone = true;
    };
  }, [sha, turn]);
  const list = Array.isArray(files) ? files : [];
  const linked = useLinkedFile(props.target, list);
  return (
    <div>
      <div className="flex items-center gap-2 px-4 py-2 text-xs text-muted-foreground">
        <p className="flex min-w-0 flex-1 gap-2">
          <bdi dir="ltr" className="shrink-0 font-mono">
            {sha.slice(0, 7)}
          </bdi>
          <bdi className="truncate">{title}</bdi>
        </p>
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="max-lg:min-h-11"
          onClick={onAllCommits}
        >
          {text("all_commits")}
        </Button>
      </div>
      {files === null ? (
        <LoadingState name="pull-request-commit" skeleton={<Bone className="mx-4 h-3 w-48" />} />
      ) : files === "failed" ? (
        <EmptyState
          variant="compact"
          title={text("commit_failed")}
          action={{ label: text("retry"), onClick: () => setTurn(turn + 1) }}
        />
      ) : !list.length ? (
        <EmptyState variant="compact" title={text("no_files")} />
      ) : (
        <div className="border-t border-border/70">
          {list.map((file) => (
            <FilePart
              key={file.path}
              file={file}
              threads={[]}
              past
              {...props}
              target={file.path === linked ? props.target : null}
            />
          ))}
        </div>
      )}
    </div>
  );
}

export function PullCode({ commit, ...props }: CodeProps) {
  const known = props.detail.events.find((event) => event.kind === "commit" && event.id === commit);
  return known?.kind === "commit" ? (
    <CommitCode key={known.id} sha={known.id} title={known.title} {...props} />
  ) : (
    <AllCode {...props} />
  );
}

function AllCode({ detail, onAllCommits: _, ...props }: Omit<CodeProps, "commit">) {
  const { files } = detail;
  const linked = useLinkedFile(props.target, files);
  if (detail.patchMissing)
    return (
      <EmptyState
        variant="compact"
        title={text("diff_failed")}
        action={{ label: text("retry"), onClick: () => void props.actions.reload() }}
      />
    );
  if (!files.length) return <EmptyState variant="compact" title={text("no_files")} />;
  const threads = detail.events.filter((event) => event.kind === "thread");
  return (
    <div>
      <p className="px-4 py-2 text-xs text-muted-foreground tabular-nums">
        {text("viewed_count", {
          n: files.filter((file) => file.viewed === "yes").length,
          total: files.length,
        })}
      </p>
      <div className="border-t border-border/70">
        {files.map((file) => (
          <FilePart
            key={file.path}
            file={file}
            threads={threads.filter((thread) => thread.path === file.path)}
            {...props}
            target={file.path === linked ? props.target : null}
          />
        ))}
      </div>
    </div>
  );
}

function FilePart({
  file,
  threads,
  target,
  past = false,
  drafts,
  setDrafts,
  onViewed,
  actions,
  ...talk
}: Omit<CodeProps, "detail" | "commit" | "onAllCommits"> & {
  file: PullFile;
  threads: PullThread[];
  /** The file shows an old commit, which takes no comment and no mark. */
  past?: boolean;
}) {
  const viewed = file.viewed === "yes";
  const [open, setOpen] = React.useState(!viewed);
  const { path, hunks } = file;
  const [whole, setWhole] = React.useState<{
    /** The texts belong to these hunks only. */
    hunks: PullFile["hunks"];
    texts: { before: string; after: string } | "loading" | "failed";
  } | null>(null);
  const texts = whole && whole.hunks === hunks ? whole.texts : null;
  const all = React.useMemo(
    () => (hunks && texts && typeof texts === "object" ? fullFile(hunks, texts) : null),
    [hunks, texts],
  );
  const parts = React.useMemo(
    () =>
      (all ? [all] : (hunks ?? [])).map((lines) => ({
        lines,
        file: { path, before: "", after: lines.map((line) => line.text).join("\n") },
      })),
    [path, hunks, all],
  );
  const range = target?.range;
  const marked = React.useMemo(
    () => (range ? linkedLines(parts.flatMap(({ lines }) => lines), range) : undefined),
    [parts, range],
  );
  const root = React.useRef<HTMLElement>(null);
  const reached = React.useRef<DiffTarget | null>(null);
  React.useEffect(() => {
    if (target) setOpen(true);
  }, [target]);
  React.useEffect(() => {
    if (!target || !open || reached.current === target) return;
    // The lines of a withheld file can come later, and the link then goes to them.
    if (hunks) reached.current = target;
    const line = root.current?.querySelector("[data-picked]");
    (line ?? root.current)?.scrollIntoView({ block: line ? "center" : "start" });
  }, [target, open, hunks]);
  const unfold = () => {
    if (all) return setWhole(null);
    setOpen(true);
    setWhole({ hunks, texts: "loading" });
    const keep = (next: { before: string; after: string } | "failed") =>
      setWhole((now) => (now?.hunks === hunks ? { hunks, texts: next } : now));
    actions.fullTexts(file).then(keep, () => keep("failed"));
  };
  const own = past ? [] : drafts.filter((draft) => draft.path === file.path);
  return (
    <section ref={root} className="border-b border-border/70">
      <div className="sticky top-0 z-10 flex items-center bg-card pe-2 hover:bg-accent">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="flex min-h-10 min-w-0 flex-1 cursor-pointer items-center gap-2 ps-4 pe-2 text-start text-[12.5px]"
        >
          <Caret open={open} />
          <FileGlyph path={file.path} />
          <bdi dir="ltr" className="flex min-w-0 flex-1" title={file.path}>
            <PathLabel path={file.path} />
          </bdi>
          {file.viewed === "changed" && (
            <span className="shrink-0 text-[11px] text-[var(--warning)]">
              {text("viewed_changed")}
            </span>
          )}
          <Counts added={file.additions} removed={file.deletions} className="shrink-0" />
        </button>
        {file.unfolds && (
          <IconAction
            label={text("unchanged_lines")}
            icon={Rows}
            aria-pressed={Boolean(all)}
            aria-busy={texts === "loading"}
            disabled={texts === "loading"}
            className={cn(all && "text-primary")}
            onClick={unfold}
          />
        )}
        {!past && onViewed && (
          <IconAction
            label={text(viewed ? "unmark_viewed" : "mark_viewed")}
            icon={CheckCircle}
            aria-pressed={viewed}
            className={cn(viewed && "text-primary")}
            onClick={() => {
              onViewed(file.path, !viewed);
              setOpen(viewed);
            }}
          />
        )}
      </div>
      {open && (
        <div>
          {!hunks &&
            (file.withheld ? (
              <WithheldLines path={path} load={actions.loadLines} />
            ) : (
              <p className="px-4 py-3 text-xs text-muted-foreground">{text("no_lines")}</p>
            ))}
          {texts && texts !== "loading" && !all && (
            <p role="alert" className="px-4 py-2 text-xs text-muted-foreground">
              {text(texts === "failed" ? "unchanged_failed" : "file_changed")}
            </p>
          )}
          <div className="overflow-x-auto">
            {parts.map((part, n) => (
              <React.Fragment key={n}>
                {n > 0 && <div aria-hidden className="h-2 bg-muted/80" />}
                <DiffView
                  file={part.file}
                  lines={part.lines}
                  foldable={Boolean(all)}
                  ranges
                  marked={marked}
                  comments={own}
                  onComment={
                    past || !onViewed
                      ? undefined
                      : (comment) => setDrafts([...drafts, { ...comment, id: crypto.randomUUID() }])
                  }
                  onRemoveComment={(id) => setDrafts(drafts.filter((draft) => draft.id !== id))}
                  onEditComment={(id, body) =>
                    setDrafts(
                      drafts.map((draft) => (draft.id === id ? { ...draft, text: body } : draft)),
                    )
                  }
                />
              </React.Fragment>
            ))}
          </div>
          {threads.length > 0 && (
            <div className="flex flex-col gap-4 border-t border-border/70 px-4 py-3">
              {threads.map((thread) => (
                <Thread key={thread.id} thread={thread} {...talk} />
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
