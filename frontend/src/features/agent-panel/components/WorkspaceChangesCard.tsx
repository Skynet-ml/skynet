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
import {
  lineCommentId,
  placeLineComment,
  quoteLine,
  type LineComment,
} from "@/shared/ui/agent/line-comments";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { Spinner } from "@/shared/ui/spinner";

import { useWizardStateOptional } from "../hooks/use-wizard-state";
import type { ExtraRepository } from "../lib/chat-workspace";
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

/** Where the agent finds a repository: it works in the chat's own one, and an added one has a folder. */
const pathPrefix = (own: boolean, changes: ChatChanges | null) =>
  own || !changes?.folder ? "" : `${changes.folder}/`;

/** The hunks of a comment's file in an answer. */
const hunksOf = (comment: LineComment, prefix: string, changes: ChatChanges | null) =>
  changes?.files.find((file) => prefix + file.path === comment.path)?.hunks ?? [];

/** The lines of a comment's file, as they are now, that an answer shows. */
const linesOf = (comment: LineComment, prefix: string, changes: ChatChanges | null) =>
  hunksOf(comment, prefix, changes)
    .flatMap(numbered)
    .flatMap(({ newNo, text }) => (newNo === undefined ? [] : [{ no: newNo, text }]));

/** Take back a mark that came only from a diff that did not show the line. */
const settled = (comment: LineComment): LineComment =>
  comment.unsure ? { ...comment, changed: false, unsure: false } : comment;

/** Put a draft that the old answer shows on its line in a newer answer, or mark it when that line is not certain. */
function placeDraft(
  comment: LineComment,
  prefix: string,
  before: ChatChanges | null,
  now: ChatChanges,
): LineComment {
  const draft = settled(comment);
  const old = linesOf(comment, prefix, before);
  const lines = linesOf(comment, prefix, now);
  const isSame = (no: number) =>
    old.find((line) => line.no === no)?.text === lines.find((line) => line.no === no)?.text;
  // With the same line above it, the line did not move, also when its text is there twice.
  if (isSame(comment.line) && isSame(comment.line - 1)) return draft;
  const placed = placeLineComment(draft, lines, old);
  const isGone = !lines.some((line) => quoteLine(line.text) === comment.quote);
  return isGone && !draft.changed ? { ...placed, unsure: true } : placed;
}

/**
 * Check a draft that the old answer for a branch does not show, so that answer cannot tell where its line went.
 * The draft stays. It gets the mark when the new answer shows another text on its line. With its line not
 * shown, it gets the mark when a turn changed the file's hunks, or when an equal line came or went.
 */
function checkDraft(
  comment: LineComment,
  prefix: string,
  {
    known,
    last,
    now,
    turned,
  }: Record<"known" | "last", ChatChanges | null> & {
    now: ChatChanges;
    turned: boolean;
  },
): LineComment {
  const equalIn = (changes: ChatChanges | null) =>
    linesOf(comment, prefix, changes)
      .filter((line) => quoteLine(line.text) === comment.quote)
      .map((line) => line.no);
  const hunks = (changes: ChatChanges | null) => JSON.stringify(hunksOf(comment, prefix, changes));
  const equal = equalIn(now);
  if (equal.includes(comment.line)) return settled(comment);
  const seen = equalIn(last);
  const changed =
    linesOf(comment, prefix, now).some((line) => line.no === comment.line) ||
    (turned
      ? hunks(known ?? last) !== hunks(now)
      : equal.some((no) => !seen.includes(no)) || (equalIn(known).length > 0 && !equal.length));
  return changed && !comment.changed ? { ...comment, changed, unsure: true } : comment;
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
  prefix,
  startOpen,
  comments,
}: {
  file: ChatChangedFile;
  /** Where the agent finds the file's repository; the comments name the file with it. */
  prefix: string;
  startOpen: boolean;
  comments: Comments;
}) {
  const [open, setOpen] = React.useState(startOpen);
  const parts = React.useMemo(
    () =>
      file.hunks.map((hunk) => {
        const lines = numbered(hunk);
        return {
          lines,
          file: { path: prefix + file.path, before: "", after: hunk.lines.join("\n") },
        };
      }),
    [file, prefix],
  );
  const own = comments.list.filter((comment) => comment.path === prefix + file.path);
  const shown = own.map((comment) => ({ ...comment, id: lineCommentId(comment) }));
  const byId = (id: string) => own.find((comment) => lineCommentId(comment) === id);
  // A file with a comment opens, so the comment does not hide.
  const visible = open || own.length > 0;
  return (
    <section className="border-b border-border/70" data-changed-file={prefix + file.path}>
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
                  onComment={(comment) => {
                    const line = part.lines.find(({ newNo }) => newNo === comment.line);
                    comments.add({ ...comment, quote: line && quoteLine(line.text) });
                  }}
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

type OpenChanges = (path?: string, comment?: string) => void;

const cardKey = ({ repository, branch }: ExtraRepository, n: number) =>
  [repository.toLowerCase(), branch, n === 0].join("\n");

/**
 * The changes of all repositories of a web chat, one card for each.
 *
 * The caller keys it with the chat, so another chat starts empty.
 *
 * Args:
 *   chatId: The chat's source key.
 *   repositories: The chat's own GitHub repository first, then the ones that the user added.
 *   busy: The agent works now. The cards read the changes when a turn ends, never on a timer.
 */
export function WorkspaceChanges({
  chatId,
  repositories,
  busy,
}: {
  chatId: string;
  repositories: readonly ExtraRepository[];
  busy: boolean;
}) {
  const wizard = useWizardStateOptional();
  const [cards, setCards] = React.useState<ReadonlyMap<string, OpenChanges>>(new Map());
  const register = React.useCallback((prefix: string, open: OpenChanges | null) => {
    setCards((before) => {
      const next = new Map(before);
      if (open) next.set(prefix, open);
      else next.delete(prefix);
      return next;
    });
  }, []);
  // The draft of each chat keeps its comments, but a repository that leaves this chat takes its own ones along.
  const folders = React.useRef(new Map<string, string>());
  const remember = React.useCallback((key: string, prefix: string) => {
    folders.current.set(key, prefix);
  }, []);
  const keys = repositories.map(cardKey);
  React.useEffect(() => {
    const known = [...folders.current];
    const left = known.filter(([key]) => !keys.includes(key));
    if (!left.length) return;
    const folderOf = ({ path }: LineComment) =>
      known.find(([, prefix]) => prefix && path.startsWith(prefix))?.[1] ?? "";
    for (const comment of wizard?.lineComments ?? []) {
      // Only a comment of these cards has a quote.
      if (comment.quote !== undefined && left.some(([, prefix]) => prefix === folderOf(comment)))
        wizard?.removeLineComment(comment);
    }
    left.forEach(([key]) => folders.current.delete(key));
  });
  const cardsRef = React.useRef(cards);
  React.useEffect(() => {
    cardsRef.current = cards;
  }, [cards]);

  // A comment's chip in the composer opens its line here, unless a Changes pane already does that.
  const setViewChanges = wizard?.setViewChanges;
  const paneOpen = wizard?.viewChanges ?? null;
  const mine = React.useRef<NonNullable<typeof paneOpen> | null>(null);
  const hasCards = cards.size > 0;
  React.useEffect(() => {
    if (!setViewChanges || (paneOpen && paneOpen !== mine.current)) return;
    if (!hasCards) {
      if (paneOpen) setViewChanges(null);
      return;
    }
    mine.current ??= (path, _paths, comment) => {
      const known = [...cardsRef.current];
      // The chat's own repository has no prefix, so it takes what no added one takes.
      const card =
        known.find(([prefix]) => prefix && path?.startsWith(prefix)) ??
        known.find(([prefix]) => !prefix) ??
        known[0];
      card?.[1](path, comment);
    };
    if (!paneOpen) setViewChanges(mine.current);
  }, [setViewChanges, paneOpen, hasCards]);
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

  return repositories.map(({ repository }, n) => (
    <WorkspaceChangesCard
      key={keys[n]}
      id={keys[n]!}
      chatId={chatId}
      repository={repository}
      own={n === 0}
      named={repositories.length > 1}
      busy={busy}
      register={register}
      remember={remember}
    />
  ));
}

/**
 * What a web chat changed in one repository, above the composer: the number of files and lines.
 * It opens the diff, where a comment on a line goes to the agent with the next message.
 *
 * Args:
 *   chatId: The chat's source key.
 *   repository: The GitHub repository, `owner/name`.
 *   own: Whether it is the chat's own repository, not an added one.
 *   named: Whether the card shows the repository's name.
 *   busy: The agent works now.
 *   register: Tells the caller how to open this card's diff, while it has one.
 *   id: The card's key.
 *   remember: Tells the caller the folder of this card's files.
 */
function WorkspaceChangesCard({
  chatId,
  repository,
  own,
  named,
  busy,
  register,
  id: cardId,
  remember,
}: {
  chatId: string;
  repository: string;
  own: boolean;
  named: boolean;
  busy: boolean;
  register: (prefix: string, open: OpenChanges | null) => void;
  id: string;
  remember: (key: string, prefix: string) => void;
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
  // The newest answer, and the newest one of each branch. A turn makes the files uncertain.
  const newest = React.useRef<ChatChanges | null>(null);
  const answers = React.useRef(new Map<string, ChatChanges>());
  // Also at the start: a turn can change the files while the chat and its drafts are off screen.
  const uncertain = React.useRef(true);
  const working = React.useRef(busy);
  // A ref, because it changes with the composer draft on screen, and that must not start a read.
  const placeComments = React.useRef(wizard?.placeLineComments);
  React.useEffect(() => {
    placeComments.current = wizard?.placeLineComments;
  }, [wizard?.placeLineComments]);
  const body = React.useRef<HTMLDivElement>(null);

  const load = React.useCallback(
    async (branch: string) => {
      // Only the newest answer counts: an older one can be of another branch.
      reading.current?.abort();
      const read = new AbortController();
      reading.current = read;
      setLoading(true);
      const { source, id } = parseSourceKey(chatId);
      try {
        const changes = await getChatChanges(id, repository, branch, source, read.signal);
        if (read.signal.aborted) return;
        // Another branch gives another diff of the same files, so only a turn moves the drafts then.
        // A newer answer for the same branch can hold a turn that this view did not see.
        const known = answers.current.get(branch);
        const last = newest.current;
        const turned = uncertain.current;
        if (turned || known) {
          const prefix = pathPrefix(own, changes);
          const isShown = (comment: LineComment) =>
            linesOf(comment, prefix, known ?? last).some(
              ({ no, text }) => no === comment.line && quoteLine(text) === comment.quote,
            );
          // Only an answer that shows the draft's line can tell where the line went.
          const place = (comment: LineComment) => {
            if (isShown(comment)) return placeDraft(comment, prefix, known ?? last, changes);
            if (!last) {
              // Back in the chat, there is no earlier answer: one near line with the same text is the draft's line.
              const found = placeLineComment(settled(comment), linesOf(comment, prefix, changes));
              if (!found.changed) return found;
            }
            return checkDraft(comment, prefix, {
              known: known ?? null,
              last,
              now: changes,
              turned,
            });
          };
          // Only a comment of these cards has a quote; the Changes pane places its own ones.
          placeComments.current?.((comment) =>
            comment.quote === undefined ? comment : place(comment),
          );
        }
        uncertain.current = working.current;
        newest.current = changes;
        answers.current.set(branch, changes);
        setShown(changes);
        if (!branch) setSummary(changes);
        setError(null);
      } catch (failure) {
        if (read.signal.aborted) return;
        // Lines of another branch must not stay under the new branch's name.
        setShown(null);
        setError(
          failure instanceof ApiError && failure.status === 409
            ? failure.message
            : msg("agent.changes.load_failed"),
        );
      } finally {
        if (!read.signal.aborted) setLoading(false);
      }
    },
    [chatId, repository, own],
  );

  const againstRef = React.useRef(against);
  React.useEffect(() => {
    againstRef.current = against;
  }, [against]);
  React.useEffect(() => {
    working.current = busy;
    if (busy) uncertain.current = true;
    else void load(againstRef.current);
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

  const prefix = pathPrefix(own, shown ?? summary);
  React.useEffect(() => {
    if (!hasChanges) return;
    remember(cardId, prefix);
    register(prefix, openDialog);
    return () => register(prefix, null);
  }, [hasChanges, prefix, openDialog, register, remember, cardId]);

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
      add: (comment) => wizard?.addLineComment(comment),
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
        {named && (
          <bdi dir="ltr" className="min-w-0 truncate text-xs text-muted-foreground">
            {repository}
          </bdi>
        )}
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
          // It also stops a read of the other branch, and a turn can end during a compare.
          void load("");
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
                prefix={prefix}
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
