"use client";

import * as React from "react";

import {
  Caret,
  CodeAppearanceStyle,
  CommentBoxes,
  Counts,
  DiffView,
  FileGlyph,
  PathLabel,
  type DiffLine,
} from "@/features/submit";
import { fullFile } from "@/features/pull-requests";
import { EngineError } from "@/features/local-engine";
import { isKnownEngineChat } from "@/features/local-engine/chats";
import {
  engineBranches,
  engineChanges,
  engineCommits,
  engineFileTexts,
  EngineGitCard,
  engineMsg,
  WHOLE_CHAT,
  type EngineCommit,
} from "@/features/local-engine/files";
import {
  ApiError,
  getChatBranches,
  getChatChanges,
  type ChatChangedFile,
  type ChatChanges,
} from "@/shared/lib/api";
import { useWait } from "@/shared/hooks/use-wait";
import { parseSourceKey } from "@/shared/lib/api-route";
import { setDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { holdsQuery } from "@/shared/ui/agent/chat-find";
import { ChatFind } from "@/shared/ui/agent/chat-find-bar";
import { lineCommentId, type LineComment } from "@/shared/ui/agent/line-comments";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Columns, Paragraph, Rows } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { IconAction } from "@/shared/ui/repo-item";
import { Bone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { WaitProgress } from "@/shared/ui/wait-progress";

import { openPull, useLinkedChanges } from "../hooks/use-linked-changes";
import { useWizardStateOptional } from "../hooks/use-wizard-state";
import type { ExtraRepository } from "../lib/chat-workspace";
import { placeDraft, withOrigin, type Answer } from "../lib/place-draft";
import { BranchChip, useBranches } from "./WorkspaceChip";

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
  private: "agent.changes.private",
} as const;

/** What the dialog compares. The start view is what the card counts. */
interface View {
  /** Another branch; empty is the chat's own one, or the last commit of a local folder. */
  against: string;
  /** Only the changes of this turn. */
  turn: number | null;
  /** Only the changes of this commit. */
  commit: EngineCommit | null;
  ignoreSpace: boolean;
}

const START: View = { against: "", turn: null, commit: null, ignoreSpace: false };
/** A turn and a commit have the lines of their own time, not of now. */
const isPast = (view: View) => view.turn !== null || view.commit !== null;
const isStart = (view: View) => !view.against && !isPast(view) && !view.ignoreSpace;
/** The value of a commit in the list; a turn is a number there. */
const commitValue = ({ repository, sha }: EngineCommit) => `${repository}:${sha}`;

/** Two views can compare with one commit and show other lines, so each has its own name for it. */
const commitOf = (commit: string | null, { turn, commit: picked, ignoreSpace }: View) =>
  commit &&
  [commit, turn !== null && `turn ${turn}`, picked && "commit", ignoreSpace && "no space"]
    .filter(Boolean)
    .join(" ");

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

// The number of the last state of the files, over all cards: a draft stays when its card goes away.
let lastState = 0;

/** The comments on the lines of the diff, and what the user does with them. */
interface Comments {
  list: readonly LineComment[];
  add: (comment: LineComment, file: ChatChangedFile) => void;
  remove: (comment: LineComment) => void;
  edit: (comment: LineComment, text: string) => void;
}

/** One changed file: its name, its counts, and its lines while it is open. */
function ChangedFileSection({
  file,
  prefix,
  startOpen,
  comments,
  query,
  mode,
  readTexts,
}: {
  file: ChatChangedFile;
  /** Where the agent finds the file's repository; the comments name the file with it. */
  prefix: string;
  startOpen: boolean;
  comments: Comments;
  /** The text to find; a closed file that holds it opens. */
  query: string;
  mode: "unified" | "split";
  /** Reads the full file on both sides, to show its unchanged lines. Null: this view cannot. */
  readTexts: ((file: ChatChangedFile) => Promise<{ before: string; after: string }>) | null;
}) {
  const [open, setOpen] = React.useState(startOpen);
  const [whole, setWhole] = React.useState<{
    /** The texts belong to this diff only. */
    file: ChatChangedFile;
    texts: { before: string; after: string } | "loading" | "failed";
  } | null>(null);
  const texts = whole?.file === file ? whole.texts : null;
  const all = React.useMemo(
    () => (texts && typeof texts === "object" ? fullFile(file.hunks.map(numbered), texts) : null),
    [file, texts],
  );
  const unfolds =
    readTexts !== null &&
    file.hunks.length > 0 &&
    !file.note &&
    !file.cut &&
    (file.change === "edited" || file.change === "renamed");
  const unfold = () => {
    if (all) return setWhole(null);
    if (!readTexts) return;
    setOpen(true);
    setWhole({ file, texts: "loading" });
    const keep = (next: { before: string; after: string } | "failed") =>
      setWhole((now) => (now?.file === file ? { file, texts: next } : now));
    readTexts(file).then(keep, () => keep("failed"));
  };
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
  const holds = React.useMemo(
    () => holdsQuery(query, file.hunks.flatMap((hunk) => hunk.lines.map((line) => line.slice(1)))),
    [query, file],
  );
  return (
    <section
      className="border-b border-border/70"
      data-changed-file={prefix + file.path}
      // The find bar opens a closed file with this mark, and closes it again at the end.
      data-find-step={holds || undefined}
    >
      <div className="sticky top-0 z-10 flex items-center bg-card hover:bg-accent">
        <button
          type="button"
          aria-expanded={visible}
          onClick={() => setOpen(!visible)}
          className="flex min-w-0 flex-1 items-center gap-2 px-4 py-2 text-start text-[12.5px]"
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
        {unfolds && (
          <IconAction
            label={msg("pull_requests.unchanged_lines")}
            icon={Rows}
            aria-pressed={Boolean(all)}
            aria-busy={texts === "loading"}
            disabled={texts === "loading"}
            className={cn("me-2", all && "text-primary")}
            onClick={unfold}
          />
        )}
      </div>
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
          {texts && texts !== "loading" && !all && (
            <p role="alert" className="px-4 pb-2 text-[12.5px] text-muted-foreground">
              {msg(
                texts === "failed"
                  ? "pull_requests.unchanged_failed"
                  : "pull_requests.file_changed",
              )}
            </p>
          )}
          <div className="overflow-x-auto">
            {/* A draft finds its line again in the hunks only, so the full file takes no new comment. */}
            {all && (
              <DiffView
                file={{
                  path: prefix + file.path,
                  before: "",
                  after: all.map((line) => line.text).join("\n"),
                }}
                lines={all}
                foldable
                mode={mode}
                comments={shown}
              />
            )}
            {!all &&
              parts.map((part, n) => (
                <React.Fragment key={n}>
                  {n > 0 && <div aria-hidden className="h-2 bg-muted/80" />}
                  <DiffView
                    file={part.file}
                    lines={part.lines}
                    ranges
                    mode={mode}
                    comments={shown}
                    onComment={(comment) => comments.add(comment, file)}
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

/** Changed files before their data: the row of each file, and the lines of the open one. */
function ChangedFilesBones() {
  return ["w-56", "w-40", "w-48"].map((width, n) => (
    <div key={width} className="border-b border-border/70">
      <div className="flex h-9 items-center gap-2 px-4">
        <Bone className="size-3.5 rounded-sm" />
        <Bone className={cn("h-3", width)} />
        <Bone className="ms-auto h-3 w-12" />
      </div>
      {n === 0 && (
        <div dir="ltr" className="space-y-2.5 px-4 pb-3">
          {["w-3/5", "w-2/5", "w-1/2", "w-3/4", "w-1/3"].map((line) => (
            <Bone key={line} className={cn("h-3", line)} />
          ))}
        </div>
      )}
    </div>
  ));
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
 *   local: The chat works in a folder of this computer. `repositories` then holds only that folder.
 */
export function WorkspaceChanges({
  chatId,
  repositories,
  busy,
  local = false,
}: {
  chatId: string;
  repositories: readonly ExtraRepository[];
  busy: boolean;
  local?: boolean;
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

  const { id } = parseSourceKey(chatId);
  const isEngine = local && isKnownEngineChat(id);
  const openCommit = React.useRef<((sha: string) => void) | null>(null);
  useLinkedChanges(isEngine ? id : null, openCommit);
  return (
    <>
      {repositories.map(({ repository }, n) => (
        <WorkspaceChangesCard
          key={keys[n]}
          id={keys[n]!}
          chatId={chatId}
          repository={repository}
          own={n === 0}
          named={repositories.length > 1}
          busy={busy}
          local={local}
          register={register}
          remember={remember}
          openCommit={n === 0 ? openCommit : undefined}
        />
      ))}
      {isEngine && <EngineGitCard chatId={id} onOpenPull={openPull} />}
    </>
  );
}

/** Load the branches of a local chat's folder each time the dialog opens; an agent can make new ones. */
function useFolderBranches(chatId: string, active: boolean) {
  const [list, setList] = React.useState<{
    names: string[];
    main: string | null;
    failed?: boolean;
  } | null>(null);
  React.useEffect(() => {
    if (!active) return;
    let gone = false;
    const { source, id } = parseSourceKey(chatId);
    (source === "local" && isKnownEngineChat(id) ? engineBranches(id) : getChatBranches(id, source))
      .then((found) => {
        if (!gone) setList({ names: found.branches.map((each) => each.name), main: found.base });
      })
      .catch(() => {
        if (!gone) setList({ names: [], main: null, failed: true });
      });
    return () => {
      gone = true;
    };
  }, [chatId, active]);
  return list;
}

/** Load the commits of an engine chat's branch each time the dialog opens. A failed read shows none. */
function useCommits(chatId: string, active: boolean) {
  const [list, setList] = React.useState<readonly EngineCommit[]>([]);
  React.useEffect(() => {
    const { source, id } = parseSourceKey(chatId);
    if (!active || source !== "local" || !isKnownEngineChat(id)) return;
    let gone = false;
    void engineCommits(id)
      .catch(() => [])
      .then((found) => {
        if (!gone) setList(found);
      });
    return () => {
      gone = true;
    };
  }, [chatId, active]);
  return list;
}

/**
 * What a chat changed in one repository, above the composer: the number of files and lines.
 * It opens the diff, where a comment on a line goes to the agent with the next message.
 *
 * Args:
 *   chatId: The chat's source key.
 *   repository: The GitHub repository, `owner/name`.
 *   own: Whether it is the chat's own repository, not an added one.
 *   named: Whether the card shows the repository's name.
 *   busy: The agent works now.
 *   local: It is the folder of a local chat, with a diff for each turn.
 *   register: Tells the caller how to open this card's diff, while it has one.
 *   id: The card's key.
 *   remember: Tells the caller the folder of this card's files.
 *   openCommit: Gets the function that shows one commit, for a link in the chat.
 */
function WorkspaceChangesCard({
  chatId,
  repository,
  own,
  named,
  busy,
  local,
  register,
  id: cardId,
  remember,
  openCommit,
}: {
  chatId: string;
  repository: string;
  own: boolean;
  named: boolean;
  busy: boolean;
  local: boolean;
  register: (prefix: string, open: OpenChanges | null) => void;
  id: string;
  remember: (key: string, prefix: string) => void;
  openCommit?: React.RefObject<((sha: string) => void) | null>;
}) {
  const wizard = useWizardStateOptional();
  const [summary, setSummary] = React.useState<Answer | null>(null);
  const [shown, setShown] = React.useState<Answer | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [loading, setLoading] = React.useState(false);
  const [open, setOpen] = React.useState(false);
  const [view, setView] = React.useState(START);
  const { against, turn, commit, ignoreSpace } = view;
  const { diffLayout: mode, diffHideSpace, diffFiles } = useDevicePrefs();
  const [query, setQuery] = React.useState("");
  const repositoryBranches = useBranches(local ? null : repository, open);
  const folderBranches = useFolderBranches(chatId, local && open);
  const branches = local ? folderBranches : repositoryBranches;
  const commits = useCommits(chatId, local && open);
  const wait = useWait({
    key: "chat-changes",
    active: open && loading,
    subject: `${against}|${turn ?? ""}|${commit?.sha ?? ""}`,
    // A read that goes on behind the closed dialog does not say how long one takes.
    failed: !open || error !== null,
  });
  const [target, setTarget] = React.useState<{ path?: string; comment?: string } | null>(null);
  const reading = React.useRef<AbortController | null>(null);
  // The newest answer against each commit.
  const answers = React.useRef(new Map<string | null, Answer>());
  const state = React.useRef(0);
  // An answer waits while a comment box is open, so the box and its words stay on their line.
  const boxes = React.useRef(0);
  const waiting = React.useRef<(() => void) | null>(null);
  const countBoxes = React.useCallback((change: 1 | -1) => {
    boxes.current += change;
    // One click can close a box and open another, so the count is read after both.
    queueMicrotask(() => {
      if (boxes.current) return;
      waiting.current?.();
      waiting.current = null;
    });
  }, []);
  const working = React.useRef(busy);
  // A ref, because it changes with the composer draft on screen, and that must not start a read.
  const placeComments = React.useRef(wizard?.placeLineComments);
  React.useEffect(() => {
    placeComments.current = wizard?.placeLineComments;
  }, [wizard?.placeLineComments]);
  const body = React.useRef<HTMLDivElement>(null);
  const findMarker = React.useRef<HTMLSpanElement>(null);

  const show = React.useCallback(
    (changes: ChatChanges, view: View) => {
      const commit = commitOf(changes.commit, view);
      const before = answers.current.get(commit);
      // The files can change while the agent works, and also from another tab.
      if (
        working.current ||
        (before?.state === state.current &&
          JSON.stringify(before.files) !== JSON.stringify(changes.files))
      ) {
        state.current = ++lastState;
      }
      const now = { ...changes, commit, state: state.current };
      answers.current.set(now.commit, now);
      const prefix = pathPrefix(own, now);
      // The lines of an old turn or a commit say nothing about where a line is now.
      if (!isPast(view))
        placeComments.current?.((comment) =>
          placeDraft(comment, { card: cardId, prefix, now, before }),
        );
      setShown(now);
      if (isStart(view)) setSummary(now);
      setError(null);
    },
    [cardId, own],
  );

  const load = React.useCallback(
    async (view: View) => {
      // Only the newest answer counts: an older one can be of another branch.
      reading.current?.abort();
      waiting.current = null;
      const read = new AbortController();
      reading.current = read;
      setLoading(true);
      const { source, id } = parseSourceKey(chatId);
      let apply: () => void;
      try {
        const changes =
          local && isKnownEngineChat(id)
            ? await engineChanges(id, view)
            : await getChatChanges(
                id,
                local ? "" : repository,
                view.against,
                source,
                read.signal,
                view,
              );
        apply = () => show(changes, view);
      } catch (failure) {
        apply = () => {
          // Lines of another branch must not stay under the new branch's name.
          setShown(null);
          setError(
            (failure instanceof ApiError && failure.status === 409) ||
              (failure instanceof EngineError && failure.code === "refused")
              ? failure.message
              : msg("agent.changes.load_failed"),
          );
          // After a turn, nothing shows where the lines are now.
          placeComments.current?.((comment) =>
            comment.origin?.card === cardId && comment.origin.state !== state.current
              ? { ...comment, changed: true }
              : comment,
          );
        };
      }
      if (read.signal.aborted) return;
      setLoading(false);
      if (boxes.current) waiting.current = apply;
      else apply();
    },
    [chatId, repository, local, cardId, show],
  );

  const viewRef = React.useRef(view);
  React.useEffect(() => {
    viewRef.current = view;
  }, [view]);
  const pick = (change: Partial<View>) => {
    const next = { ...view, ...change };
    setView(next);
    setShown(null);
    void load(next);
  };
  React.useEffect(() => {
    working.current = busy;
    // New at the start too: a turn can change the files while the chat and its drafts are off screen.
    state.current = ++lastState;
    if (!busy) void load(viewRef.current);
  }, [busy, load]);
  React.useEffect(
    () => () => {
      reading.current?.abort();
      waiting.current = null;
    },
    [],
  );

  const openDialog = React.useCallback(
    (path?: string, comment?: string) => {
      setTarget({ path, comment });
      setOpen(true);
      // A comment can be on a line that only its white space changes.
      if (local && diffHideSpace && comment === undefined && isStart(viewRef.current)) {
        const next = { ...START, ignoreSpace: true };
        setView(next);
        setShown(null);
        void load(next);
      } else void load(viewRef.current);
    },
    [load, local, diffHideSpace],
  );

  React.useEffect(() => {
    if (!openCommit) return;
    openCommit.current = (sha) => {
      const next = {
        ...START,
        commit: { sha, subject: "", repository: "" },
        ignoreSpace: diffHideSpace,
      };
      setTarget(null);
      setOpen(true);
      setView(next);
      setShown(null);
      void load(next);
    };
    return () => {
      openCommit.current = null;
    };
  }, [openCommit, load, diffHideSpace]);

  const hasChanges = !!summary && summary.file_count > 0;
  const turns = summary?.turns ?? [];
  // After a commit the folder has no changes, but its turns still have theirs.
  const hasDiff = hasChanges || turns.length > 0;
  const available = hasDiff || (error !== null && summary === null);

  const prefix = pathPrefix(own, shown ?? summary);
  React.useEffect(() => {
    if (!hasDiff) return;
    remember(cardId, prefix);
    register(prefix, openDialog);
    return () => register(prefix, null);
  }, [hasDiff, prefix, openDialog, register, remember, cardId]);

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

  const past = isPast(view);
  const comments = React.useMemo<Comments>(
    () => ({
      // A turn or a commit has the line numbers of its own time, so it shows only the comments made on it.
      list: (wizard?.lineComments ?? []).filter(
        (comment) => !past || comment.origin?.commit === shown?.commit,
      ),
      add: (comment, file) =>
        shown && wizard?.addLineComment(withOrigin(comment, { card: cardId, answer: shown, file })),
      remove: (comment) => wizard?.removeLineComment(comment),
      edit: (comment, text) => wizard?.updateLineComment(comment, text),
    }),
    [wizard, shown, cardId, past],
  );

  const { source, id: engineId } = parseSourceKey(chatId);
  const readTexts =
    local && source === "local" && turn === null && isKnownEngineChat(engineId)
      ? (file: ChatChangedFile) => engineFileTexts(engineId, view, file)
      : null;

  // A link can show a commit of a chat that has no changes now.
  if (!available && !(open && commit)) return null;
  const ownBranch = shown?.branch ?? summary?.branch ?? branches?.main ?? null;
  const current = against || ownBranch;
  const count = (changes: ChatChanges) =>
    formatMsg("agent.changes.files", { count: changes.file_count });
  // The button names the layout that it gives.
  const ModeIcon = mode === "unified" ? Columns : Rows;
  const modeLabel = msg(
    mode === "unified"
      ? "submit.agentic_ide.review.split_diff"
      : "submit.agentic_ide.review.unified_diff",
  );
  const firstBranch = branches?.main ?? branches?.names[0] ?? "";
  return (
    <div className="px-4 py-1">
      {available && (
        <button
          type="button"
          onClick={() => openDialog()}
          data-testid="chat-changes-card"
          className="flex w-full items-center gap-2 rounded-lg border border-border bg-card px-3 py-2 text-start text-sm transition-colors hover:bg-accent"
        >
          <span className="min-w-0 flex-1 truncate">
            {hasChanges
              ? count(summary)
              : msg(
                  hasDiff
                    ? "submit.agentic_ide.review.no_file_changes"
                    : "agent.changes.load_failed",
                )}
          </span>
          {named && (
            <bdi dir="ltr" className="min-w-0 truncate text-xs text-muted-foreground">
              {repository}
            </bdi>
          )}
          {hasChanges && <Counts added={summary.added} removed={summary.removed} />}
        </button>
      )}
      <Dialog
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          if (next || isStart(view)) return;
          // The card always counts against the chat's own branch, so the dialog starts there too.
          setView(START);
          setShown(summary);
          setError(null);
          // It also stops a read of the other view, and a turn can end during a compare.
          void load(START);
        }}
      >
        <DialogContent
          aria-describedby={undefined}
          // In a comment box or the find bar, Escape is for that. From elsewhere it does not drop unsaved words.
          onEscapeKeyDown={(event) => {
            if (
              (event.target as Element).closest("[role=search]") ||
              (event.target as Element).closest("[data-comment-draft]") ||
              body.current?.querySelector('[data-comment-draft="unsaved"]')
            )
              event.preventDefault();
          }}
          className="flex h-[85dvh] flex-col gap-0 overflow-hidden bg-card p-0 [--dialog-close-y:1.467rem] any-pointer-coarse:[--dialog-close-y:30px] max-sm:h-dvh max-sm:max-h-none max-sm:max-w-none max-sm:rounded-none max-sm:border-0 sm:max-w-[min(72rem,92vw)]"
        >
          <CodeAppearanceStyle />
          <DialogTitleRow
            title={msg("submit.agentic_ide.review.changed_files")}
            className="shrink-0 border-b border-border/70 px-4 py-3 pe-12 any-pointer-coarse:min-h-[60px] any-pointer-coarse:justify-center"
          />
          <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-border/70 px-4 py-1.5 text-xs text-muted-foreground">
            <bdi className="min-w-0 truncate">
              {local ? (shown ?? summary)?.repository : repository}
            </bdi>
            {local && (
              <Select
                value={
                  commit
                    ? commitValue(commit)
                    : turn !== null
                      ? `${turn}`
                      : against
                        ? "branch"
                        : "uncommitted"
                }
                onValueChange={(next) => {
                  const picked = commits.find((each) => commitValue(each) === next) ?? null;
                  pick({
                    against: next === "branch" ? firstBranch : "",
                    turn: picked || next === "branch" || next === "uncommitted" ? null : Number(next),
                    commit: picked,
                  });
                }}
              >
                <SelectTrigger
                  size="sm"
                  className="h-7 text-xs"
                  aria-label={msg("agent.changes.scope")}
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="uncommitted">{msg("agent.changes.uncommitted")}</SelectItem>
                  <SelectItem value="branch" disabled={!firstBranch}>
                    {msg("agent.changes.against_branch")}
                  </SelectItem>
                  {turns.length > 1 && isKnownEngineChat(parseSourceKey(chatId).id) && (
                    <SelectItem value={`${WHOLE_CHAT}`}>
                      {engineMsg("local_engine.changes.whole_chat")}
                    </SelectItem>
                  )}
                  {[...turns].reverse().map((each) => (
                    <SelectItem key={each} value={`${each}`}>
                      {formatMsg("agent.changes.turn", { turn: each })}
                    </SelectItem>
                  ))}
                  {(commit && !commits.some((each) => commitValue(each) === commitValue(commit))
                    ? [commit, ...commits]
                    : commits
                  ).map((each) => (
                    <SelectItem key={commitValue(each)} value={commitValue(each)}>
                      <bdi className="block max-w-72 truncate">
                        {[each.repository, each.sha.slice(0, 7), each.subject]
                          .filter(Boolean)
                          .join(" ")}
                      </bdi>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
            {current && (!local || against) && (
              <span className="flex items-center gap-1">
                {msg("agent.changes.compare")}
                <BranchChip
                  current={current}
                  branches={branches}
                  label={msg("agent.changes.compare")}
                  onPick={(name) => {
                    pick({ against: !local && name === ownBranch ? "" : name });
                  }}
                />
              </span>
            )}
            <TooltipButton tooltip={msg("submit.agentic_ide.review.hide_white_space")}>
              <button
                type="button"
                aria-pressed={ignoreSpace}
                aria-label={msg("submit.agentic_ide.review.hide_white_space")}
                onClick={() => pick({ ignoreSpace: !ignoreSpace })}
                className={cn(
                  "grid size-7 place-items-center transition-colors hover:bg-accent hover:text-foreground",
                  ignoreSpace && "bg-accent text-foreground",
                )}
              >
                <Paragraph className="size-3.5" aria-hidden="true" />
              </button>
            </TooltipButton>
            <TooltipButton tooltip={modeLabel}>
              <button
                type="button"
                aria-label={modeLabel}
                onClick={() => setDevicePrefs({ diffLayout: mode === "unified" ? "split" : "unified" })}
                className="grid size-7 place-items-center transition-colors hover:bg-accent hover:text-foreground"
              >
                <ModeIcon className="size-3.5" aria-hidden="true" />
              </button>
            </TooltipButton>
            {loading && shown && (
              <Spinner name="chat-changes-reload" className="size-3.5" idle={null} />
            )}
            {shown && (
              <span className="ms-auto flex items-center gap-2" data-testid="chat-changes-total">
                {count(shown)}
                <Counts added={shown.added} removed={shown.removed} />
              </span>
            )}
          </div>
          <div className="relative flex min-h-0 flex-1 flex-col">
            <div ref={body} className="min-h-0 flex-1 overflow-y-auto" tabIndex={0}>
              {error && !loading && (
                <div role="alert" className="flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
                  <p className="min-w-0 flex-1">{error}</p>
                  <button type="button" className="underline" onClick={() => void load(view)}>
                    {msg("agent.changes.retry")}
                  </button>
                </div>
              )}
              {loading && !shown && (
                <div
                  className={cn("flex h-full flex-col items-center", wait && "justify-center px-4")}
                >
                  <LoadingState
                    wait={wait}
                    srLabel={msg("shared.agent.ui_loading")}
                    skeleton={<ChangedFilesBones />}
                  />
                  <WaitProgress wait={wait} label={msg("shared.agent.ui_loading")} />
                </div>
              )}
              <div className="relative">
                {loading && shown && (
                  <WaitProgress floating wait={wait} label={msg("shared.agent.ui_loading")} />
                )}
                <div
                  aria-busy={loading || undefined}
                  className={cn("transition-opacity", loading && "opacity-60")}
                >
                  <span ref={findMarker} hidden />
                  <ChatFind marker={findMarker} onQuery={setQuery} />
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
                  <CommentBoxes.Provider value={countBoxes}>
                    {shown?.files.map((file, n) => (
                      <ChangedFileSection
                        key={file.path}
                        file={file}
                        prefix={prefix}
                        startOpen={
                          diffFiles === "open" ||
                          target?.path === file.path ||
                          (diffFiles === "auto" && linesBefore(shown.files, n + 1) <= OPEN_LINES)
                        }
                        comments={comments}
                        query={query}
                        mode={mode}
                        readTexts={readTexts}
                      />
                    ))}
                  </CommentBoxes.Provider>
                  {shown && shown.file_count === 0 && (
                    <p className="px-4 py-3 text-sm text-muted-foreground">
                      {msg("submit.agentic_ide.review.no_file_changes")}
                    </p>
                  )}
                </div>
              </div>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
