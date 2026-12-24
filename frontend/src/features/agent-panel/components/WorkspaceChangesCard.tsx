"use client";

import * as React from "react";

import {
  Caret,
  CodeAppearanceStyle,
  Counts,
  DiffView,
  FileGlyph,
  PathLabel,
  type DiffLine,
} from "@/features/submit";
import {
  ApiError,
  getChatChanges,
  listGithubBranches,
  type ChatChangedFile,
  type ChatChanges,
} from "@/shared/lib/api";
import { parseSourceKey } from "@/shared/lib/api-route";
import { formatMsg, msg } from "@/shared/lib/messages";
import { lineCommentId, type LineComment } from "@/shared/ui/agent/line-comments";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { Spinner } from "@/shared/ui/spinner";

import { useWizardStateOptional } from "../hooks/use-wizard-state";
import { BranchChip } from "./WorkspaceChip";

// More lines than this make the dialog slow to open, so the later files start closed.
const OPEN_LINES = 2_000;

const CHANGE_LABELS = {
  added: "submit.agentic_ide.review.status.added",
  edited: "submit.agentic_ide.review.status.modified",
  removed: "submit.agentic_ide.review.status.deleted",
  renamed: "agent.changes.renamed",
} as const;

const NOTE_LABELS = {
  too_large: "submit.agentic_ide.review.issue.too_large",
  binary: "submit.agentic_ide.review.issue.binary",
  link: "agent.changes.link",
  mode: "agent.changes.mode",
} as const;

const lineCount = (file: ChatChangedFile) =>
  file.hunks.reduce((sum, hunk) => sum + hunk.lines.length, 0);

/** Count the lines of the first `end` files. */
const linesBefore = (files: readonly ChatChangedFile[], end: number) =>
  files.slice(0, end).reduce((sum, file) => sum + lineCount(file), 0);

/** Give each line of a hunk its number on both sides. */
function numbered(hunk: ChatChangedFile["hunks"][number]): DiffLine[] {
  let oldNo = hunk.old_start;
  let newNo = hunk.new_start;
  return hunk.lines.map((line) => {
    const text = line.slice(1);
    if (line[0] === "+") return { kind: "add", text, newNo: newNo++ };
    if (line[0] === "-") return { kind: "del", text, oldNo: oldNo++ };
    return { kind: "same", text, oldNo: oldNo++, newNo: newNo++ };
  });
}

/** The comments on the lines of the diff, and what the user does with them. */
interface Comments {
  list: readonly LineComment[];
  add: (comment: LineComment) => void;
  remove: (comment: LineComment) => void;
  edit: (comment: LineComment, text: string) => void;
}

/** One changed file: its name, its counts, and its lines while it is open. */
function ChangedFileSection({
  file,
  startOpen,
  comments,
}: {
  file: ChatChangedFile;
  startOpen: boolean;
  comments: Comments;
}) {
  const [open, setOpen] = React.useState(startOpen);
  const parts = React.useMemo(
    () =>
      file.hunks.map((hunk) => {
        const lines = numbered(hunk);
        return { lines, file: { path: file.path, before: "", after: hunk.lines.join("\n") } };
      }),
    [file],
  );
  const own = comments.list.filter((comment) => comment.path === file.path);
  const shown = own.map((comment) => ({ ...comment, id: lineCommentId(comment) }));
  const byId = (id: string) => own.find((comment) => lineCommentId(comment) === id);
  // A file with a comment opens, so the comment does not hide.
  const visible = open || own.length > 0;
  return (
    <section className="border-b border-border/70" data-changed-file={file.path}>
      <button
        type="button"
        aria-expanded={visible}
        onClick={() => setOpen(!visible)}
        className="sticky top-0 z-10 flex w-full items-center gap-2 bg-card px-4 py-2 text-start text-[12.5px] hover:bg-accent"
      >
        <Caret open={visible} />
        <FileGlyph path={file.path} />
        {/* The file name comes from the chat's files, so it stays in one left-to-right box. */}
        <bdi dir="ltr" className="flex min-w-0 flex-1" title={file.path}>
          <PathLabel path={file.path} />
        </bdi>
        <span className="shrink-0 text-[11px] text-muted-foreground">
          {msg(CHANGE_LABELS[file.change])}
        </span>
        <Counts added={file.added ?? 0} removed={file.removed ?? 0} className="shrink-0" />
      </button>
      {visible && (
        <div>
          {file.old_path && (
            <p className="px-4 pb-1 text-[12px] text-muted-foreground">
              {msg("agent.changes.old_name")}{" "}
              <bdi dir="ltr" className="break-all font-mono">
                {file.old_path}
              </bdi>
            </p>
          )}
          {file.note && (
            <p className="px-4 pb-2 text-[12.5px] text-muted-foreground">
              {msg(NOTE_LABELS[file.note])}
            </p>
          )}
          <div className="overflow-x-auto">
            {parts.map((part, n) => (
              <React.Fragment key={n}>
                {n > 0 && <div aria-hidden className="h-2 bg-muted/80" />}
                <DiffView
                  file={part.file}
                  lines={part.lines}
                  comments={shown}
                  onComment={comments.add}
                  onRemoveComment={(id) => {
                    const comment = byId(id);
                    if (comment) comments.remove(comment);
                  }}
                  onEditComment={(id, text) => {
                    const comment = byId(id);
                    if (comment) comments.edit(comment, text);
                  }}
                />
              </React.Fragment>
            ))}
          </div>
          {file.cut && (
            <p role="note" className="px-4 py-2 text-[12.5px] font-medium">
              {msg("agent.changes.cut")}
            </p>
          )}
        </div>
      )}
    </section>
  );
}

/**
 * What a web chat changed in its repository, above the composer: the number of files and lines.
 * It opens the diff, where a comment on a line goes to the agent with the next message.
 *
 * The caller keys the card with the chat and the repository, so a new one starts empty.
 *
 * Args:
 *   chatId: The chat's source key.
 *   repository: The chat's GitHub repository, `owner/name`.
 *   busy: The agent works now. The card reads the changes when a turn ends, never on a timer.
 */
export function WorkspaceChangesCard({
  chatId,
  repository,
  busy,
}: {
  chatId: string;
  repository: string;
  busy: boolean;
}) {
  const wizard = useWizardStateOptional();
  const [summary, setSummary] = React.useState<ChatChanges | null>(null);
  const [shown, setShown] = React.useState<ChatChanges | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [loading, setLoading] = React.useState(false);
  const [open, setOpen] = React.useState(false);
  const [against, setAgainst] = React.useState("");
  const [branches, setBranches] = React.useState<{ names: string[]; main: string | null } | null>(
    null,
  );
  const [target, setTarget] = React.useState<{ path?: string; comment?: string } | null>(null);
  const reading = React.useRef<AbortController | null>(null);
  const body = React.useRef<HTMLDivElement>(null);

  const load = React.useCallback(
    async (branch: string) => {
      // Only the newest answer counts: an older one can be of another branch.
      reading.current?.abort();
      const own = new AbortController();
      reading.current = own;
      setLoading(true);
      const { source, id } = parseSourceKey(chatId);
      try {
        const changes = await getChatChanges(id, branch, source, own.signal);
        if (own.signal.aborted) return;
        setShown(changes);
        if (!branch) setSummary(changes);
        setError(null);
      } catch (failure) {
        if (own.signal.aborted) return;
        // Lines of another branch must not stay under the new branch's name.
        setShown(null);
        setError(
          failure instanceof ApiError && failure.status === 409
            ? failure.message
            : msg("agent.changes.load_failed"),
        );
      } finally {
        if (!own.signal.aborted) setLoading(false);
      }
    },
    [chatId],
  );

  const againstRef = React.useRef(against);
  React.useEffect(() => {
    againstRef.current = against;
  }, [against]);
  React.useEffect(() => {
    if (!busy) void load(againstRef.current);
  }, [busy, load]);
  React.useEffect(() => () => reading.current?.abort(), []);

  const openDialog = React.useCallback(
    (path?: string, comment?: string) => {
      setTarget({ path, comment });
      setOpen(true);
      void load(againstRef.current);
    },
    [load],
  );

  const hasChanges = !!summary && summary.file_count > 0;
  const available = hasChanges || (error !== null && summary === null);

  // A comment's chip in the composer opens its line here, unless a Changes pane already does that.
  const setViewChanges = wizard?.setViewChanges;
  const paneOpen = wizard?.viewChanges ?? null;
  const mine = React.useRef<NonNullable<typeof paneOpen> | null>(null);
  React.useEffect(() => {
    if (!setViewChanges || !hasChanges || (paneOpen && paneOpen !== mine.current)) return;
    if (!mine.current) mine.current = (path, _paths, comment) => openDialog(path, comment);
    if (!paneOpen) setViewChanges(mine.current);
  }, [setViewChanges, paneOpen, hasChanges, openDialog]);
  const paneRef = React.useRef(paneOpen);
  React.useEffect(() => {
    paneRef.current = paneOpen;
  }, [paneOpen]);
  React.useEffect(
    () => () => {
      if (mine.current && paneRef.current === mine.current) setViewChanges?.(null);
      mine.current = null;
    },
    [setViewChanges],
  );

  // The comments ride with the next message, so they must not go to the chat that the user opens next.
  const clearComments = wizard?.clearLineComments;
  const commented = React.useRef(false);
  React.useEffect(
    () => () => {
      if (commented.current) clearComments?.();
    },
    [clearComments],
  );

  React.useEffect(() => {
    if (!open || branches) return;
    let gone = false;
    listGithubBranches(repository)
      .then((list) => {
        if (!gone) setBranches({ names: list.branches, main: list.default_branch });
      })
      // The view still works; only the other branches are missing.
      .catch(() => undefined);
    return () => {
      gone = true;
    };
  }, [open, branches, repository]);

  React.useEffect(() => {
    if (!open || !shown || loading || !target) return;
    const root = body.current;
    const find = (name: string, value?: string) =>
      value === undefined
        ? undefined
        : [...(root?.querySelectorAll<HTMLElement>(`[${name}]`) ?? [])].find(
            (el) => el.getAttribute(name) === value,
          );
    const found = find("data-comment-id", target.comment) ?? find("data-changed-file", target.path);
    found?.scrollIntoView({ block: "center" });
    setTarget(null);
  }, [open, shown, loading, target]);

  const comments = React.useMemo<Comments>(
    () => ({
      list: wizard?.lineComments ?? [],
      add: (comment) => {
        commented.current = true;
        wizard?.addLineComment({ path: comment.path, line: comment.line, text: comment.text });
      },
      remove: (comment) => wizard?.removeLineComment(comment),
      edit: (comment, text) => wizard?.updateLineComment(comment, text),
    }),
    [wizard],
  );

  if (!available) return null;
  const ownBranch = shown?.branch ?? summary?.branch ?? branches?.main ?? null;
  const current = against || ownBranch;
  const count = (changes: ChatChanges) =>
    formatMsg("agent.changes.files", { count: changes.file_count });
  return (
    <div className="px-4 py-1">
      <button
        type="button"
        onClick={() => openDialog()}
        data-testid="chat-changes-card"
        className="flex w-full items-center gap-2 rounded-lg border border-border bg-card px-3 py-2 text-start text-sm transition-colors hover:bg-accent"
      >
        <span className="min-w-0 flex-1 truncate">
          {hasChanges ? count(summary) : msg("agent.changes.load_failed")}
        </span>
        {hasChanges && <Counts added={summary.added} removed={summary.removed} />}
      </button>
      <Dialog
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          if (next || !against) return;
          // The card always counts against the chat's own branch, so the dialog starts there too.
          setAgainst("");
          setShown(summary);
          setError(null);
        }}
      >
        <DialogContent
          aria-describedby={undefined}
          className="flex h-[85dvh] flex-col gap-0 overflow-hidden bg-card p-0 max-sm:h-dvh max-sm:max-h-none max-sm:max-w-none max-sm:rounded-none max-sm:border-0 sm:max-w-[min(72rem,92vw)]"
        >
          <CodeAppearanceStyle />
          <DialogTitleRow
            title={msg("submit.agentic_ide.review.changed_files")}
            className="shrink-0 border-b border-border/70 px-4 py-3 pe-12"
          />
          <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-border/70 px-4 py-1.5 text-xs text-muted-foreground">
            <bdi className="min-w-0 truncate">{repository}</bdi>
            {current && (
              <span className="flex items-center gap-1">
                {msg("agent.changes.compare")}
                <BranchChip
                  current={current}
                  branches={branches}
                  label={msg("agent.changes.compare")}
                  onPick={(name) => {
                    const next = name === ownBranch ? "" : name;
                    setAgainst(next);
                    setShown(null);
                    void load(next);
                  }}
                />
              </span>
            )}
            {loading && <Spinner className="size-3.5" />}
            {shown && (
              <span className="ms-auto flex items-center gap-2" data-testid="chat-changes-total">
                {count(shown)}
                <Counts added={shown.added} removed={shown.removed} />
              </span>
            )}
          </div>
          <div ref={body} className="min-h-0 flex-1 overflow-y-auto" tabIndex={0}>
            {error && !loading && (
              <div role="alert" className="flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
                <p className="min-w-0 flex-1">{error}</p>
                <button type="button" className="underline" onClick={() => void load(against)}>
                  {msg("agent.changes.retry")}
                </button>
              </div>
            )}
            {shown && shown.file_count > shown.files.length && (
              <p role="note" className="px-4 py-2 text-sm font-medium">
                {formatMsg("agent.changes.more_files", {
                  shown: shown.files.length,
                  count: shown.file_count,
                })}
              </p>
            )}
            {shown && shown.uncounted > 0 && (
              <p role="note" className="px-4 py-2 text-sm font-medium">
                {formatMsg("agent.changes.uncounted", { count: shown.uncounted })}
              </p>
            )}
            {shown?.files.map((file, n) => (
              <ChangedFileSection
                key={file.path}
                file={file}
                startOpen={linesBefore(shown.files, n + 1) <= OPEN_LINES}
                comments={comments}
              />
            ))}
            {shown && shown.file_count === 0 && (
              <p className="px-4 py-3 text-sm text-muted-foreground">
                {msg("submit.agentic_ide.review.no_file_changes")}
              </p>
            )}
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
