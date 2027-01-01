"use client";

import * as React from "react";
import { toast } from "react-toastify";

import {
  queueAgentPrompt,
  readPaneTabs,
  savePaneTabs,
  subscribePaneTabs,
  takeAdopted,
  turnState,
  useGeneralistPanelStateOptional,
  useWizardStateOptional,
  type DraftFiles,
  type FileLinkHost,
} from "@/features/agent-panel";
import {
  newPaneChat,
  openPaneTab,
  PaneHost,
  parsePaneTabs,
  type FilePickerProps,
  type PaneTabs,
  type PaneTabsSnapshot,
} from "@/features/artifacts";
import { isKnownEngineChat } from "@/features/local-engine/chats";
import { useWait } from "@/shared/hooks/use-wait";
import { useIsPhone } from "@/shared/hooks/use-device-class";
import { parseSourceKey } from "@/shared/lib/api-route";
import { readDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { resolveFileLink } from "@/shared/lib/file-links";
import { pressesCommand, setPanelOpen } from "@/shared/lib/key-rules";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { FOCUS_RING_INSET } from "@/shared/lib/focus-ring";
import { usePanelShare } from "@/shared/lib/panel-share";
import { moveByArrowKeys } from "@/shared/lib/radio-navigation";
import { openInDefaultApp, type FileTarget } from "@/shared/ui/agent/file-actions";
import type { FileLinks } from "@/shared/ui/agent/markdown-media";
import { lineCommentId } from "@/shared/ui/agent/line-comments";
import { SlidingRow } from "@/shared/ui/sliding-row";

import type { RepoSource } from "../lib/repo-files";
import { repoBaseText } from "../lib/repo-run";
import { METRIC_FILE, RUN_FILE } from "../lib/wizard-v2";
import { isChanged, keepFiles, lineMap, turnChanges, type DraftFile } from "./draft-changes";
import { FileDialog } from "./review/file-dialog";
import { dirName, type RepoFile } from "./review/lib";
import type { PaneComment } from "./review/parts";
import { OpenFilePicker } from "./review/open-file-picker";
import { LocalFilesView } from "./review/local-files";
import { ReviewPane, type FileMark } from "./review/review-pane";
import { clampShare, shareRange, snapAt, type Snap } from "./split";

const ASCENT_TOML = "ascent.toml";
// The entry files are new in the draft; the repository never holds them.
const DRAFT_ONLY = new Set([RUN_FILE, METRIC_FILE]);
// Below this width the chat and the pane become two tabs.
const TABS_BELOW_PX = 1024;
// The pane saves its tabs this long after the last change, so a burst of changes saves once.
const SAVE_TABS_MS = 600;

type RepoRead = { text: string } | { issue: "binary" | "too_large" | "missing" };
const NO_READS: ReadonlyMap<string, RepoRead | null> = new Map();
const NO_FILES: readonly string[] = [];
const NO_TREE = { files: NO_FILES, settled: false, failed: false };
// The Chat and Pane tabs on touch: the bar holds a 44px touch area and its border. The tab and its
// fill stay as high as with a mouse, and the area goes past them.
const TOUCH_TABS_CLASS =
  "any-pointer-coarse:[&>[role=tablist]]:h-[45px] any-pointer-coarse:[&>[role=tablist]>[role=tab]]:relative any-pointer-coarse:[&>[role=tablist]>[role=tab]]:min-h-0! any-pointer-coarse:[&>[role=tablist]>[role=tab]]:after:absolute any-pointer-coarse:[&>[role=tablist]>[role=tab]]:after:inset-x-0 any-pointer-coarse:[&>[role=tablist]>[role=tab]]:after:top-1/2 any-pointer-coarse:[&>[role=tablist]>[role=tab]]:after:h-[44px] any-pointer-coarse:[&>[role=tablist]>[role=tab]]:after:-translate-y-1/2";

// Each chat keeps its own pane open state while the app runs; a chat not seen yet starts closed.
const paneOpenByChat = new Map<string, boolean>();
// The chats whose pane already opened by itself on the agent's first change.
const autoOpenedChats = new Set<string>();
// A new chat has no key until its first turn, so a remount loses its pane. The phone and
// desktop shells differ, so a resize across them mounts the page again (SKY-1162). The new
// chat's IDE notes its pane here while it is mounted. A new IDE takes it only from an IDE
// that is still mounted, for another device class and the same account: that is the shell
// swap. A new chat started on purpose, a fresh visit and a saved chat start clean.
type NewChatPane = {
  owner: object;
  phone: boolean;
  account: string | null;
  open: boolean;
  autoOpened: boolean;
  tabs: PaneTabsSnapshot | null;
  /** The number that keys the new chat's shells. */
  paneChat: number;
};
let newChatPane: NewChatPane | null = null;

/**
 * Read files from the repository, each once.
 *
 * Args:
 *   repo: The run's repository, or null.
 *   paths: The files to read.
 *
 * Returns:
 *   reads: each read file's text or issue; a path still loading has no entry.
 *     A failed read maps to null, and the next change to the paths reads it again.
 *   retry: reads the failed paths again.
 */
function useRepoReads(
  repo: RepoSource | null,
  paths: readonly string[],
): { reads: ReadonlyMap<string, RepoRead | null>; retry: () => void } {
  const [read, setRead] = React.useState<{
    repo: RepoSource | null;
    results: ReadonlyMap<string, RepoRead | null>;
  }>({
    repo,
    results: new Map(),
  });
  const requested = React.useRef<{ repo: RepoSource | null; paths: Set<string> }>({
    repo,
    paths: new Set(),
  });
  const key = paths.join("\n");
  // A bump reads the failed paths again.
  const [attempt, setAttempt] = React.useState(0);

  React.useEffect(() => {
    if (requested.current.repo !== repo) requested.current = { repo, paths: new Set() };
    if (!repo) return;
    for (const path of key ? key.split("\n") : []) {
      if (DRAFT_ONLY.has(path) || requested.current.paths.has(path)) continue;
      requested.current.paths.add(path);
      const settle = (result: RepoRead | null) =>
        setRead((prev) => {
          // A late read from a repository the user left must not replace the current one.
          if (requested.current.repo !== repo) return prev;
          const results = new Map(prev.repo === repo ? prev.results : []);
          results.set(path, result);
          return { repo, results };
        });
      repo.read(path).then(settle, () => {
        // A later change to the draft's paths reads the file again; the
        // effect does not run on a render alone, so a failing read cannot loop.
        requested.current.paths.delete(path);
        settle(null);
      });
    }
  }, [repo, key, attempt]);

  const retry = React.useCallback(() => {
    // The failed paths lose their null entry, so they show as loading again.
    setRead((prev) => ({
      repo: prev.repo,
      results: new Map([...prev.results].filter(([, result]) => result !== null)),
    }));
    setAttempt((n) => n + 1);
  }, []);
  return { reads: read.repo === repo ? read.results : NO_READS, retry };
}

/**
 * List the repository's files once its tree arrives.
 *
 * Args:
 *   repo: The run's repository, or null.
 *
 * Returns:
 *   files: the file paths, sorted; none while the tree loads or when it fails.
 *   settled: the tree arrived or failed.
 *   failed: the tree did not load.
 */
function useRepoTree(repo: RepoSource | null): {
  files: readonly string[];
  settled: boolean;
  failed: boolean;
} {
  const [tree, setTree] = React.useState<{
    repo: RepoSource | null;
    files: readonly string[];
    settled: boolean;
    failed: boolean;
  }>({ repo, ...NO_TREE });
  React.useEffect(() => {
    if (!repo) return;
    let live = true;
    repo.tree.then(
      (index) =>
        live &&
        setTree({ repo, files: [...index.files].sort(), settled: true, failed: false }),
      () => live && setTree({ repo, files: NO_FILES, settled: true, failed: true }),
    );
    return () => {
      live = false;
    };
  }, [repo]);
  return tree.repo === repo ? tree : NO_TREE;
}

/** Two sources of the same project; another branch or commit of it is a new source. */
function sameProject(a: RepoSource, b: RepoSource | null): boolean {
  if (a === b) return true;
  const [one, two] = [a.origin, b?.origin];
  if (one?.kind === "local") return two?.kind === "local" && one.folder === two.folder;
  return (
    one !== undefined &&
    two?.kind === "host" &&
    one.host === two.host &&
    one.repository === two.repository
  );
}

function useWidth(): [(el: HTMLElement | null) => void, number] {
  const [el, setEl] = React.useState<HTMLElement | null>(null);
  const [width, setWidth] = React.useState(0);
  React.useEffect(() => {
    if (!el) return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry) setWidth(entry.contentRect.width);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [el]);
  return [setEl, width];
}

/**
 * The submission step of a repository run as an agentic IDE: the setup chat
 * on one side and, from its first edit, the Changes pane on the other. The
 * pane shows what the draft changed and edits the files in place. The chat
 * header's Changes button opens and closes it.
 */
export function AgenticIde({
  chat,
  texts,
  browseLocal = false,
  repo,
  busy,
  loading = false,
  readOnly = false,
  onWrite,
  deleted,
  onRestore,
  account = null,
}: {
  /** The signed-in account; a new chat's pane never moves to another account. */
  account?: string | null;
  /** The setup agent's chat, docked here. */
  chat: React.ReactNode;
  /** The draft's files, by path. */
  texts: Readonly<Record<string, string>>;
  repo: RepoSource | null;
  /** The agent is on a turn; edits wait for it. */
  busy: boolean;
  /** The files are the chat's own folder on this Mac, not a setup's draft: the Files tab lists the folder. */
  browseLocal?: boolean;
  /** The chat's draft is still loading, so `texts` are not its files yet. */
  loading?: boolean;
  /** Edits would not save now (the setup is locked or stale); they wait, as on a turn. */
  readOnly?: boolean;
  /** Write a draft file, or drop it with null. */
  onWrite: (path: string, text: string | null) => void;
  /** The repository files that the draft deletes; the Changes tab lists them. */
  deleted?: readonly string[];
  /** Keep a deleted repository file in the run again. */
  onRestore?: (path: string) => void;
}) {
  const agent = useWizardStateOptional();
  const panelState = useGeneralistPanelStateOptional();
  const chatKey = panelState?.activeChatId ?? null;
  // The Background tab reads the local backend, so a hosted chat has no jobs there.
  const chatSource = chatKey ? parseSourceKey(chatKey) : null;
  const conversationId = chatSource?.source === "local" ? chatSource.id : null;
  const setViewChanges = agent?.setViewChanges;
  const setRepoBase = agent?.setRepoBase;
  const setDraftFiles = agent?.setDraftFiles;
  const addLineComment = agent?.addLineComment;
  const setCommentLine = agent?.setCommentLine;
  const removeLineComment = agent?.removeLineComment;
  const updateLineComment = agent?.updateLineComment;
  const lineComments = agent?.lineComments;
  const setChangesToggle = agent?.setChangesToggle;
  const setRepoPaths = agent?.setRepoPaths;
  const setFileLinks = agent?.setFileLinks;
  const setChatFloat = agent?.setChatFloat;

  const [setRoot, width] = useWidth();
  const rootRef = React.useRef<HTMLDivElement | null>(null);
  const tabs = width > 0 && width < TABS_BELOW_PX;
  const [tab, setTab] = React.useState<"chat" | "pane">("chat");
  // Without the agent panel there is no new chat to keep.
  const newChat = panelState !== null && chatKey === null;
  const phone = useIsPhone();
  const [self] = React.useState(() => ({}));
  // Read in render: the swapped-out IDE is still mounted now, and unmounts in this commit.
  // An auto-opened pane with no reported tabs starts clean: the auto-open runs again. A pane opened
  // by hand shows an Overview tab, which it does not report, so its open state alone makes it kept.
  const [kept] = React.useState(() =>
    newChat &&
    (newChatPane?.tabs || (newChatPane?.open && !newChatPane.autoOpened)) &&
    newChatPane.phone !== phone &&
    newChatPane.account === account
      ? newChatPane
      : null,
  );
  const [firstPaneChat] = React.useState(() => kept?.paneChat ?? newPaneChat());
  // Each user open of the pane shows its Overview page.
  const [overviewAsk, setOverviewAsk] = React.useState(0);
  const [paneOpen, setPaneOpen] = React.useState(() =>
    chatKey ? (paneOpenByChat.get(chatKey) ?? false) : (kept?.open ?? false),
  );
  // A chat switch without a remount takes that chat's state. A blank chat that
  // its first turn names (null to an id) keeps the state it has.
  const [paneChat, setPaneChat] = React.useState(chatKey);
  if (paneChat !== chatKey) {
    setPaneChat(chatKey);
    if (paneChat !== null) setPaneOpen(chatKey ? (paneOpenByChat.get(chatKey) ?? false) : false);
  }
  React.useEffect(() => {
    if (!newChat) return;
    newChatPane = {
      owner: self,
      phone,
      account,
      open: false,
      autoOpened: kept?.autoOpened ?? false,
      tabs: kept?.tabs ?? null,
      paneChat: firstPaneChat,
    };
    return () => {
      if (newChatPane?.owner === self) newChatPane = null;
    };
  }, [newChat, self, phone, account, kept, firstPaneChat]);
  React.useEffect(() => {
    if (chatKey) paneOpenByChat.set(chatKey, paneOpen);
    else if (newChatPane?.owner === self) newChatPane.open = paneOpen;
  }, [chatKey, self, paneOpen]);
  const [chatShare, setChatShare] = usePanelShare(chatKey);
  const { panelMotion } = useDevicePrefs();
  const [focus, setFocus] = React.useState<{
    path: string;
    paths?: readonly string[];
    comment?: string;
  } | null>(null);
  // The chat's width follows the divider at once while it is dragged, and eases otherwise.
  const [dragging, setDragging] = React.useState(false);
  // Where the divider snaps while it is dragged; the release applies it.
  const [snap, setSnap] = React.useState<Snap>(null);
  // Full view: the pane takes the full width, and the chat floats over it.
  const locked = busy || readOnly;
  const [full, setFull] = React.useState(false);
  // The chat column eases shut before the full view starts ("enter"), and eases
  // open from shut after it ends ("leave"), so the pane never jumps to its new width.
  // "leave" holds the column shut for one commit; "open" then eases it to its width.
  const [fullMove, setFullMove] = React.useState<"enter" | "leave" | "open" | null>(null);
  const chatColumn = React.useRef<HTMLElement | null>(null);
  const [chatExpanded, setChatExpanded] = React.useState(true);
  if (full && !paneOpen) setFull(false);
  if (fullMove && !paneOpen) setFullMove(null);

  // The draft when the agent's last turn started and ended, for the pane's
  // "Last turn" source. While the turn runs, its end is the draft now. When the
  // IDE mounts during a turn, that turn starts at the mount, so its earlier
  // writes show only in the whole draft.
  const [turnEdge, setTurnEdge] = React.useState<{
    busy: boolean;
    start: Readonly<Record<string, string>> | null;
    end: Readonly<Record<string, string>> | null;
  }>(() => ({ busy, start: busy ? texts : null, end: null }));
  if (turnEdge.busy !== busy)
    setTurnEdge(busy ? { busy, start: texts, end: null } : { ...turnEdge, busy, end: texts });
  const turnEnd = turnEdge.start && (turnEdge.end ?? texts);
  const turn = React.useMemo(
    () => (turnEdge.start && turnEnd ? turnChanges(turnEdge.start, turnEnd) : null),
    [turnEdge.start, turnEnd],
  );

  const draftPaths = React.useMemo(() => Object.keys(texts).sort(), [texts]);
  const basePaths = React.useMemo(
    () => (repo && !draftPaths.includes(ASCENT_TOML) ? [...draftPaths, ASCENT_TOML] : draftPaths),
    [repo, draftPaths],
  );
  // A file of the tree that the draft does not hold is read when its tab opens.
  const [opened, setOpened] = React.useState<ReadonlySet<string>>(() => new Set());
  // So is a commented file: its comments need its text to find their lines.
  const readPaths = React.useMemo(() => {
    const more = new Set([...opened, ...(lineComments ?? []).map((c) => c.path)]);
    return [...basePaths, ...[...more].filter((path) => !Object.hasOwn(texts, path))];
  }, [basePaths, opened, lineComments, texts]);
  const { reads, retry } = useRepoReads(repo, readPaths);
  const { files: treePaths, settled: treeSettled, failed: treeFailed } = useRepoTree(repo);
  const treeLoading = repo !== null && !treeSettled;
  const treeWait = useWait({
    key: "submit-repo-tree",
    active: treeLoading,
    subject: repo && JSON.stringify(repo.origin ?? repo.folder),
    failed: treeFailed,
  });
  // The base the draft changes: "" for a file the repository cannot give as text.
  // A failed or unreadable ascent.toml read maps to undefined: the repository
  // may have the file, so the Metric screen must not hold on it (SKY-693).
  const base = React.useMemo(() => {
    const known = new Map<string, string | undefined>();
    for (const [path, result] of reads) known.set(path, repoBaseText(path, result));
    for (const path of basePaths) if (DRAFT_ONLY.has(path) || !repo) known.set(path, "");
    return known;
  }, [reads, basePaths, repo]);
  // The chat's "Edited N files" card diffs a file the draft
  // did not hold yet (the repository's ascent.toml) against this base.
  // A read with no known text has no entry, so the Metric screen does not hold on it.
  const knownBase = React.useMemo(
    () =>
      new Map(
        [...base].filter((entry): entry is [string, string] => entry[1] !== undefined),
      ) as ReadonlyMap<string, string>,
    [base],
  );
  React.useEffect(() => {
    setRepoBase?.(knownBase);
  }, [setRepoBase, knownBase]);
  React.useEffect(() => () => setRepoBase?.(null), [setRepoBase]);

  // The composer's @file mentions offer the repository's files and the draft's new ones.
  const mentionPaths = React.useMemo(
    () => [...new Set([...treePaths, ...draftPaths])].sort(),
    [treePaths, draftPaths],
  );
  React.useEffect(() => {
    setRepoPaths?.(mentionPaths);
  }, [setRepoPaths, mentionPaths]);
  React.useEffect(() => () => setRepoPaths?.(null), [setRepoPaths]);

  // A file whose text did not change keeps its object, so an agent write to
  // another file does not redraw the rows of the open one.
  const [fileCache, setFileCache] = React.useState<readonly DraftFile[]>([]);
  const allFiles = keepFiles(
    fileCache,
    draftPaths.map((path) => ({ path, before: base.get(path) ?? "", after: texts[path] ?? "" })),
  );
  if (allFiles !== fileCache) setFileCache(allFiles);
  // A draft file whose base is still loading shows no diff yet, not a whole new file.
  const paneFiles = React.useMemo<RepoFile[]>(() => {
    const draft = allFiles.map((f): RepoFile => {
      if (!base.has(f.path)) return { ...f, loading: true };
      // Only an empty base needs the flag; other files keep their object, so their rows do not redraw.
      // A binary or too-large file also exists: only a missing one is new.
      const result = reads.get(f.path);
      const exists = !!result && !("issue" in result && result.issue === "missing");
      return f.before === "" && exists ? { ...f, existed: true } : f;
    });
    const rest = treePaths
      .filter((path) => !Object.hasOwn(texts, path))
      .map((path): RepoFile => {
        const result = reads.get(path);
        if (result === undefined) return { path, before: "", after: "", loading: true };
        if (result === null) return { path, before: "", after: "", issue: "unreadable" };
        if ("issue" in result) return { path, before: "", after: "", issue: result.issue };
        return { path, before: result.text, after: result.text };
      });
    return [...draft, ...rest];
  }, [allFiles, base, treePaths, texts, reads]);
  const anyChange = allFiles.some((f) => base.has(f.path) && isChanged(f));

  // The pane opens by itself once per chat, on the draft's first change. In a saved
  // chat only a turn of this mount opens it: a draft that already had changes does not.
  // After that the user decides.
  const autoOpened = React.useRef(
    chatKey ? autoOpenedChats.has(chatKey) : (kept?.autoOpened ?? false),
  );
  // Each step asks the pane to open or focus its Changes tab.
  const [changesAsk, setChangesAsk] = React.useState(0);
  React.useEffect(() => {
    if (!anyChange || autoOpened.current || (chatKey && !turnEdge.start)) return;
    autoOpened.current = true;
    if (chatKey) autoOpenedChats.add(chatKey);
    else if (newChatPane?.owner === self) newChatPane.autoOpened = true;
    setPaneOpen(true);
    setChangesAsk((n) => n + 1);
  }, [anyChange, turnEdge.start, chatKey, self]);

  const showChanges = React.useCallback(
    (path?: string, paths?: readonly string[], comment?: string) => {
      setPaneOpen(true);
      setChangesAsk((n) => n + 1);
      setTab("pane");
      if (path) setFocus({ path, paths, comment });
    },
    [setTab],
  );
  React.useEffect(() => {
    if (!setViewChanges) return;
    setViewChanges(showChanges);
    return () => setViewChanges(null);
  }, [setViewChanges, showChanges]);

  // The chat header holds the pane's button beside the pane; narrow screens use the tabs.
  React.useEffect(() => {
    if (!setChangesToggle) return;
    setChangesToggle(
      tabs
        ? null
        : {
            open: paneOpen,
            toggle: () => {
              if (!paneOpen) setOverviewAsk((n) => n + 1);
              setPaneOpen(!paneOpen);
            },
          },
    );
  }, [setChangesToggle, tabs, paneOpen]);
  React.useEffect(() => () => setChangesToggle?.(null), [setChangesToggle]);

  // The text of a file as the run has it now; undefined when it is deleted, unread or still loading.
  const textNow = React.useCallback(
    (path: string): string | undefined => {
      if (loading || deleted?.includes(path)) return undefined;
      if (Object.hasOwn(texts, path)) return texts[path];
      const result = reads.get(path);
      return result && "text" in result ? result.text : undefined;
    },
    [loading, deleted, texts, reads],
  );
  // Not from `lineComments`: the effect below changes them, so it would never settle.
  const readFailed = React.useCallback(() => {
    if ([...reads.values()].includes(null)) retry();
  }, [reads, retry]);
  // Each comment stays on its line, whoever moves it, and the agent gets the
  // right number. A layout effect, so the browser never paints the old line.
  React.useLayoutEffect(() => {
    if (!setCommentLine) return;
    setCommentLine((c) => {
      const now = textNow(c.path);
      return now === undefined || c.on === undefined ? null : lineMap(c.on, now)(c.line);
    }, readFailed);
    return () => setCommentLine(null);
  }, [setCommentLine, textNow, readFailed]);
  // A file that was not in the draft before goes away when its change is
  // undone, and its comments go with it: no line is left for them.
  const write = React.useCallback(
    (file: Pick<DraftFile, "path" | "before">, text: string) => {
      if (locked) return;
      if (text === "" && file.before === "" && !DRAFT_ONLY.has(file.path)) {
        for (const c of lineComments ?? []) if (c.path === file.path) removeLineComment?.(c);
        onWrite(file.path, null);
      } else {
        onWrite(file.path, text);
      }
    },
    [locked, onWrite, lineComments, removeLineComment],
  );

  // The chat's Undo and Reapply read and write the draft through these. A
  // write refuses when a file changed after the turn, so it never drops the user's edit.
  const draftFiles = React.useMemo<DraftFiles>(
    () => ({
      text: (path) => texts[path] ?? "",
      write: (edits, side) => {
        if (locked) return false;
        const from = side === "before" ? "applied" : "undone";
        if (turnState(edits, (path) => texts[path] ?? "") !== from) return false;
        for (const edit of edits) write(edit, side === "before" ? edit.before : edit.after);
        return true;
      },
    }),
    [texts, locked, write],
  );
  React.useEffect(() => {
    setDraftFiles?.(draftFiles);
  }, [setDraftFiles, draftFiles]);
  React.useEffect(() => () => setDraftFiles?.(null), [setDraftFiles]);

  // Stable, so the pane's lines do not redraw on every render of the IDE.
  // A user's edit that empties a new file keeps the empty file; only an undo removes it.
  const editFile = React.useCallback(
    (path: string, text: string) => {
      if (locked) return;
      onWrite(path, text);
    },
    [locked, onWrite],
  );
  const openFile = React.useCallback(
    (path: string) => {
      if (reads.get(path) === null) retry();
      setOpened((prev) => (prev.has(path) ? prev : new Set(prev).add(path)));
    },
    [reads, retry],
  );

  // The files that chat links name. The dialog keeps the link as written: its
  // path is known only when the tree arrives.
  const [link, setLink] = React.useState<{
    raw: string;
    line: number | null;
    from?: string;
  } | null>(null);
  const [mark, setMark] = React.useState<FileMark | null>(null);
  const origin = repo?.origin;
  const folder = origin?.kind === "local" ? origin.folder : null;
  const known = React.useMemo(() => new Set(mentionPaths), [mentionPaths]);
  const resolve = React.useCallback(
    (raw: string, from?: string) =>
      resolveFileLink(raw, { folder, has: (path) => known.has(path), from }),
    [folder, known],
  );
  const fileTarget = React.useCallback(
    (raw: string, from?: string): FileTarget => {
      const { path, inside, full } = resolve(raw, from);
      const read = reads.get(path);
      const saved = read && "text" in read ? read.text : undefined;
      return {
        path,
        inside,
        full: full ?? (origin?.kind === "host" ? `${origin.repository}/${path}` : path),
        source: origin ?? null,
        // The draft's own text is newer than the repository's file.
        text: Object.hasOwn(texts, path) && texts[path] !== saved ? texts[path] : undefined,
      };
    },
    [resolve, reads, origin, texts],
  );
  const showInPanel = React.useCallback((path: string, line: number | null) => {
    setMark(line === null ? null : { path, line });
    openPaneTab({ kind: "file", ref: path, preview: false });
  }, []);
  // A panel click from before the tree arrives. It waits, because only the tree
  // tells whether the panel can show the file; a newer click takes its place.
  const [waiting, setWaiting] = React.useState<{
    repo: RepoSource;
    raw: string;
    line: number | null;
  } | null>(null);
  // Another project never gets the click, also not when the reader comes back.
  if (waiting && !sameProject(waiting.repo, repo)) setWaiting(null);
  const openLink = (raw: string, line: number | null, reveal = false) => {
    setWaiting(null);
    if (reveal && folder) return openInDefaultApp(folder, raw, true);
    const { path, inside } = resolve(raw);
    if (readDevicePrefs().fileLinkTarget === "panel") {
      if (inside && known.has(path)) return showInPanel(path, line);
      if (repo && !treeSettled) return setWaiting({ repo, raw, line });
      // The panel lists no ignored or outside file, but the Mac can still open it.
      if (folder && !treeFailed && window.skynetDesktop?.openFile)
        return openInDefaultApp(folder, raw);
    }
    setLink({ raw, line });
  };
  // The chat's messages redraw when their links change, so the links read the
  // newest draft here and stay the same while the agent writes.
  const newest = React.useRef({ openLink, fileTarget });
  React.useEffect(() => {
    newest.current = { openLink, fileTarget };
  });
  React.useEffect(() => {
    if (!waiting) return;
    if (treeSettled) return newest.current.openLink(waiting.raw, waiting.line);
    const id = toast.loading(msg("submit.agentic_ide.loading_file"));
    return () => toast.dismiss(id);
  }, [waiting, treeSettled]);
  const linkHost = React.useMemo<FileLinkHost>(
    () => ({
      folder,
      has: (raw) => known.has(resolve(raw).path),
      canOpen: (raw) => repo !== null || known.has(resolve(raw).path),
      open: (raw, line, reveal) => newest.current.openLink(raw, line, reveal),
      target: (raw) => newest.current.fileTarget(raw),
    }),
    [folder, known, resolve, repo],
  );
  React.useEffect(() => {
    if (!setFileLinks) return;
    setFileLinks(linkHost);
    return () => setFileLinks(null);
  }, [setFileLinks, linkHost]);

  const linked = link && resolve(link.raw, link.from);
  const linkedPath = linked?.inside ? linked.path : null;
  React.useEffect(() => {
    if (linkedPath !== null) openFile(linkedPath);
    // Only a new path reads: `openFile` changes with each read, and a failed one must not loop.
  }, [linkedPath]);
  // Without the tree, a path in a hosted sandbox can be a file of the project.
  const unresolved =
    linked && !linked.inside && repo !== null && folder === null ? linked.path : null;
  const linkedFile = React.useMemo((): RepoFile | null => {
    if (linkedPath === null)
      return unresolved !== null && !treeSettled
        ? { path: unresolved, before: "", after: "", loading: true }
        : null;
    const listed = paneFiles.find((f) => f.path === linkedPath);
    if (listed) return listed;
    const none = { path: linkedPath, before: "", after: "" };
    if (!repo) return { ...none, issue: "missing" };
    const read = reads.get(linkedPath);
    // Until the tree arrives, a link in a file can still name another path.
    if (read === undefined || (!treeSettled && !known.has(linkedPath)))
      return { ...none, loading: true };
    if (read === null) return { ...none, issue: "unreadable" };
    if ("issue" in read) return { ...none, issue: read.issue };
    return { ...none, before: read.text, after: read.text };
  }, [linkedPath, unresolved, treeSettled, known, paneFiles, repo, reads]);
  const linkedFrom = linkedPath === null ? undefined : dirName(linkedPath);
  const dialogLinks: FileLinks = {
    local: folder !== null && typeof window !== "undefined" && !!window.skynetDesktop?.openFile,
    canOpen: (raw) => repo !== null || known.has(resolve(raw, linkedFrom).path),
    open: (raw, line, reveal) => {
      if (reveal && folder) openInDefaultApp(folder, resolve(raw, linkedFrom).path, true);
      else setLink({ raw, line, from: linkedFrom });
    },
    target: (raw) => fileTarget(raw, linkedFrom),
  };

  const comments = React.useMemo<PaneComment[]>(
    () =>
      (lineComments ?? [])
        .filter((c) => !c.lost)
        .map((c) => ({ id: lineCommentId(c), path: c.path, line: c.line, text: c.text })),
    [lineComments],
  );
  const byId = React.useMemo(() => {
    const map = new Map((lineComments ?? []).map((c) => [lineCommentId(c), c]));
    return (id: string) => map.get(id);
  }, [lineComments]);
  const comment = React.useMemo(
    () =>
      addLineComment
        ? (c: Omit<PaneComment, "id">) =>
            addLineComment({ path: c.path, line: c.line, text: c.text, on: textNow(c.path) })
        : undefined,
    [addLineComment, textNow],
  );
  const removeComment = React.useMemo(
    () =>
      removeLineComment
        ? (id: string) => {
            const c = byId(id);
            if (c) removeLineComment(c);
          }
        : undefined,
    [removeLineComment, byId],
  );
  const editComment = React.useMemo(
    () =>
      updateLineComment
        ? (id: string, text: string) => {
            const c = byId(id);
            if (c) updateLineComment(c, text);
          }
        : undefined,
    [updateLineComment, byId],
  );
  // With no measured width (tests), no motion time or under reduced motion, the full view switches at once.
  const easeFull =
    width > 0 && panelMotion > 0 && !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  const toggleFull = () => {
    if (fullMove === "enter") setFullMove(null);
    else if (!full) {
      // The floating chat starts as the composer only, so it does not cover the pane.
      setChatExpanded(false);
      if (easeFull) setFullMove("enter");
      else setFull(true);
    } else {
      setFull(false);
      if (easeFull) setFullMove("leave");
    }
  };
  const leaveFull = React.useCallback(() => {
    setFull(false);
    if (easeFull) setFullMove("leave");
  }, [easeFull]);
  const endFullMove = React.useCallback(() => {
    if (fullMove === "enter") setFull(true);
    if (fullMove === "enter" || fullMove === "open") setFullMove(null);
  }, [fullMove]);
  React.useLayoutEffect(() => {
    if (fullMove !== "leave") return;
    // Read the shut width first, so the next width eases from it.
    void chatColumn.current?.offsetWidth;
    setFullMove("open");
  }, [fullMove]);
  // A width ease that never ends (no box, or a hidden tab) must not hold the move.
  React.useEffect(() => {
    if (fullMove !== "enter" && fullMove !== "open") return;
    const id = window.setTimeout(endFullMove, 600);
    return () => window.clearTimeout(id);
  }, [fullMove, endFullMove]);

  // A tab or an artifact the agent opens shows the pane; under the tabs width it takes the screen.
  const revealArtifact = React.useCallback(() => {
    if (tabs) setTab("pane");
    else setPaneOpen(true);
  }, [tabs, setTab]);

  // Each chat keeps its pane tabs (SKY-1150). The panel's conversation load notes
  // them. A chat whose load failed saves none, so a server error does not wipe them.
  const paneStore = React.useSyncExternalStore(subscribePaneTabs, readPaneTabs, readPaneTabs);
  // A new chat's tabs are saved in memory only, so a remount restores them.
  const [savedTabs, setSavedTabs] = React.useState<{ key: string | null; tabs: PaneTabs | null }>(
    () => ({ key: chatKey, tabs: newChat ? parsePaneTabs(kept?.tabs ?? null) : null }),
  );
  // A chat change drops the old chat's tabs. A return reads the store again: it holds the
  // newest save, also one the server has not answered yet.
  if (savedTabs.key !== chatKey) setSavedTabs({ key: chatKey, tabs: null });
  else if (!savedTabs.tabs && chatKey && paneStore.tabs.has(chatKey))
    setSavedTabs({ key: chatKey, tabs: parsePaneTabs(paneStore.tabs.get(chatKey)) });
  const saved = React.useMemo(
    () => (savedTabs.tabs ? { key: savedTabs.key, tabs: savedTabs.tabs } : null),
    [savedTabs],
  );
  const pendingSave = React.useRef<{ key: string; tabs: PaneTabsSnapshot; timer: number } | null>(
    null,
  );
  const flushSave = React.useCallback(() => {
    const pending = pendingSave.current;
    if (!pending) return;
    pendingSave.current = null;
    window.clearTimeout(pending.timer);
    void savePaneTabs(pending.key, pending.tabs);
  }, []);
  const saveTabs = React.useCallback(
    (next: PaneTabsSnapshot) => {
      if (!saved) return;
      if (saved.key === null) {
        if (newChatPane?.owner === self) newChatPane.tabs = next;
        return;
      }
      if (pendingSave.current?.key !== saved.key) flushSave();
      else window.clearTimeout(pendingSave.current.timer);
      pendingSave.current = {
        key: saved.key,
        tabs: next,
        timer: window.setTimeout(flushSave, SAVE_TABS_MS),
      };
    },
    [saved, flushSave, self],
  );
  // A chat switch or an unmount saves the last change at once.
  React.useEffect(() => flushSave, [chatKey, flushSave]);
  const chatTab = React.useRef<HTMLButtonElement>(null);
  // The pane's last tab closed: the panel closes, or a narrow window shows the chat.
  const hidePane = React.useCallback(() => {
    if (tabs) setTab("chat");
    else setPaneOpen(false);
  }, [tabs, setTab]);
  const showChat = React.useCallback(() => {
    // A minimized floating chat hides its messages, so the card or the sent message shows only when it opens.
    setChatExpanded(true);
    if (!tabs || tab === "chat") return;
    setTab("chat");
    // The switch hides the pane that held the focus. A scroll to a card then moves the focus on.
    requestAnimationFrame(() => chatTab.current?.focus());
  }, [tabs, tab, setTab]);

  const review = (
    <ReviewPane
      files={paneFiles}
      treeLoading={treeLoading}
      treeWait={treeWait}
      request={focus}
      readOnly={locked}
      onEdit={editFile}
      deleted={deleted}
      onRestore={onRestore}
      onOpenFile={openFile}
      comments={comments}
      onComment={comment}
      onRemoveComment={removeComment}
      onEditComment={editComment}
      full={full}
      onFull={tabs ? undefined : toggleFull}
      turn={turn}
      target={fileTarget}
      mark={mark}
    />
  );
  const files =
    browseLocal && folder ? (
      <LocalFilesView
        folder={folder}
        engineChatId={conversationId && isKnownEngineChat(conversationId) ? conversationId : null}
      >
        {review}
      </LocalFilesView>
    ) : (
      review
    );
  const renderPicker = React.useCallback(
    (props: FilePickerProps) => (
      <OpenFilePicker files={paneFiles} treeLoading={treeLoading} treeWait={treeWait} {...props} />
    ),
    [paneFiles, treeLoading, treeWait],
  );
  const showPane = tabs ? tab === "pane" : paneOpen;
  const pane = (
    <PaneHost
      shown={showPane}
      renderPicker={renderPicker}
      hasFiles={repo !== null}
      changes={files}
      openChanges={changesAsk}
      onOpen={revealArtifact}
      onSendError={queueAgentPrompt}
      onShowChat={showChat}
      onEmpty={hidePane}
      overviewAsk={overviewAsk}
      conversationId={conversationId}
      chatKey={chatKey}
      folder={folder}
      firstPaneChat={firstPaneChat}
      adoptedChatKey={paneStore.adopted}
      onAdopted={takeAdopted}
      saved={saved?.tabs ?? null}
      onTabsChange={saveTabs}
    />
  );

  const startDrag = (event: React.PointerEvent<HTMLDivElement>) => {
    const box = rootRef.current?.getBoundingClientRect();
    if (!box) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    setDragging(true);
    // The drag drops the transition, so a running ease ends with no end event.
    setEasing(false);
    const rtl = getComputedStyle(rootRef.current!).direction === "rtl";
    // A chat under MIN_PANE gives the pane the full width; a pane under it hides.
    let last: Snap = null;
    const move = (e: PointerEvent) => {
      const x = rtl ? box.right - e.clientX : e.clientX - box.left;
      last = snapAt(x, box.width);
      setSnap(last);
      if (!last) setChatShare(x / box.width);
    };
    const target = event.currentTarget;
    const stop = (e: PointerEvent) => {
      setDragging(false);
      setSnap(null);
      if (e.type === "pointerup" && last === "end") setPaneOpen(false);
      if (e.type === "pointerup" && last === "start") setFull(true);
      target.removeEventListener("pointermove", move);
      target.removeEventListener("pointerup", stop);
      target.removeEventListener("pointercancel", stop);
    };
    target.addEventListener("pointermove", move);
    target.addEventListener("pointerup", stop);
    target.addEventListener("pointercancel", stop);
  };

  // The keys move the divider only between the two snap edges.
  const range = shareRange(width);
  const { min: chatMin, max: chatMax } = range;
  // A window resize can leave the stored share outside the range.
  const share = clampShare(chatShare, range);
  const nudge = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const rtl = getComputedStyle(event.currentTarget).direction === "rtl";
    const grow = (event.key === "ArrowRight") !== rtl;
    setChatShare(clampShare(share + (grow ? 0.02 : -0.02), range));
  };

  const tabClass = (active: boolean) =>
    cn(
      FOCUS_RING_INSET,
      "flex h-7 cursor-pointer items-center gap-1.5 rounded-soft px-2.5 text-xs font-medium press",
      active ? "text-foreground" : "text-muted-foreground hover:text-foreground",
    );
  // Only the user's rules give the panel's keys: a browser and the system use the default ones.
  React.useEffect(() => {
    setPanelOpen(showPane);
    return () => setPanelOpen(false);
  }, [showPane]);
  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const whole = pressesCommand(e, "rightPanel.toggleMaximized", false);
      if (!whole && !pressesCommand(e, "rightPanel.toggle", false)) return;
      if (e.defaultPrevented || e.isComposing || rootRef.current?.closest("[hidden]")) return;
      if (document.querySelector('[role$="dialog"][data-state="open"], [role="menu"]')) return;
      if (whole && (tabs || !paneOpen)) return;
      e.preventDefault();
      if (e.repeat) return;
      if (whole) return toggleFull();
      if (showPane) return hidePane();
      setOverviewAsk((n) => n + 1);
      revealArtifact();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });
  // The step docks the chat here only while the IDE is on screen. Off screen the
  // chat docks on another step, which must not get the floating bar.
  const floating = full && showPane && !tabs && chat != null;
  // The floating chat draws its own bar: it holds the thread, which minimizes
  // while the composer stays.
  React.useEffect(() => {
    setChatFloat?.(
      floating
        ? { expanded: chatExpanded, onExpand: setChatExpanded, onDock: leaveFull }
        : null,
    );
  }, [setChatFloat, floating, chatExpanded, leaveFull]);
  React.useEffect(() => () => setChatFloat?.(null), [setChatFloat]);
  // The chat's width in percent; null when the tabs or the full view set it.
  const pctAt = (s: number) =>
    tabs || floating ? null : !showPane || snap === "end"
        ? 100
        : snap === "start" || fullMove === "enter" || fullMove === "leave"
          ? 0
          : s * 100;
  const chatPct = pctAt(share);
  const ease = "duration-[var(--panel-motion,340ms)] ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:duration-150";
  // The pane's content keeps its open width, so it slides out from the edge
  // while the chat narrows, and does not reflow on every frame.
  // Less the 1px separator beside it.
  const paneWidth =
    !tabs && width > 0
      ? floating || snap === "start" || fullMove === "enter" || fullMove === "leave"
        ? Math.round(width)
        : Math.round(width * (1 - share)) - 1
      : undefined;
  // After the close fade, the content leaves the layout, so a clipped pane
  // does not keep drawing the open file.
  const [paneGone, setPaneGone] = React.useState(!showPane);
  if (showPane && paneGone) setPaneGone(false);
  // The tabs and a motion time of 0 hide the pane at once, with no fade to wait for.
  if (!showPane && (tabs || panelMotion === 0) && !paneGone) setPaneGone(true);
  // Widths ease only when the pane opens, closes or is nudged. A window
  // resize moves the percent-wide chat at once, so the content must too.
  // The stored share keys the ease, so a resize that clamps the share does not ease.
  const layout = String(pctAt(chatShare));
  const [easedLayout, setEasedLayout] = React.useState(layout);
  const [easing, setEasing] = React.useState(false);
  if (easedLayout !== layout) {
    setEasedLayout(layout);
    // The tabs and the full view have no width to ease, and the chat's width
    // out of them starts at auto, which does not animate: no transition would
    // end either ease.
    setEasing(panelMotion > 0 && !dragging && chatPct !== null && easedLayout !== "null");
  }
  // Under reduced motion the widths move at once; the pane's fade stays.
  // A drag eases only into a snap. Out of a snap the pane follows the pointer
  // at once: an ease there would lag behind each later move.
  const widthEase =
    !tabs &&
    ((easing && !dragging) || (dragging && snap !== null)) &&
    cn("transition-[width] motion-reduce:transition-none", ease);

  return (
    <div
      ref={(el) => {
        rootRef.current = el;
        setRoot(el);
      }}
      className={cn("flex h-full min-h-0 flex-col", TOUCH_TABS_CLASS)}
    >
      {tabs && (
        <SlidingRow
          activeKey={tab}
          pillClassName="rounded-soft bg-muted"
          className="flex h-10 shrink-0 items-center gap-1 border-b border-border/60 px-2"
          role="tablist"
          onKeyDown={moveByArrowKeys}
        >
          <button
            ref={chatTab}
            tabIndex={tab === "chat" ? 0 : -1}
            type="button"
            role="tab"
            aria-selected={tab === "chat"}
            data-active={tab === "chat"}
            className={tabClass(tab === "chat")}
            onClick={() => setTab("chat")}
          >
            {msg("submit.agentic_ide.chat_tab")}
          </button>
          <button
            tabIndex={tab === "pane" ? 0 : -1}
            type="button"
            role="tab"
            aria-selected={tab === "pane"}
            data-active={tab === "pane"}
            className={tabClass(tab === "pane")}
            onClick={() => setTab("pane")}
          >
            {msg("submit.agentic_ide.pane_tab")}
          </button>
        </SlidingRow>
      )}
      <div className="relative flex min-h-0 flex-1 overflow-hidden">
        {/* Full view keeps the same chat mounted, floating at the bottom center. It does not
            clip: the composer's slash and @file menus open above a minimized chat. */}
        <section
          ref={chatColumn}
          aria-label={msg("submit.agentic_ide.chat_tab")}
          className={cn(
            "relative min-w-0",
            floating
              ? "absolute inset-x-0 bottom-4 z-30 mx-auto flex w-[min(680px,calc(100%-2rem))] flex-col overflow-visible rounded-2xl border border-border bg-background shadow-[0_16px_48px_-12px_rgba(19,19,19,0.35)] animate-in fade-in-0 slide-in-from-bottom-2 duration-300 ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:slide-in-from-bottom-0"
              : tabs
                ? cn("flex-1", tab !== "chat" && "hidden")
                : "shrink-0",
            (snap === "start" || fullMove) && "overflow-hidden",
            widthEase,
          )}
          style={chatPct === null ? undefined : { width: `${chatPct}%` }}
          onTransitionEnd={(e) => {
            if (e.target !== e.currentTarget) return;
            setEasing(false);
            endFullMove();
          }}
        >
          {/* Floating, the dock joins the flow, so the chat's own content sets the box height.
              While the column eases in or out of the full view, its content keeps its open width. */}
          <div
            className={cn(
              floating ? "[&>*]:static!" : "h-full",
              // On touch the pane's tab row beside it is 45px high; the chat's header (h-10) keeps one bottom line with it.
              !tabs && "any-pointer-coarse:[&_[data-agent-chat]>.h-10]:h-[45px]",
            )}
            style={fullMove ? { width: Math.round(width * share), flex: "none" } : undefined}
          >
            {chat}
          </div>
        </section>
        {showPane && !tabs && !floating && (
          <div
            role="separator"
            aria-orientation="vertical"
            aria-label={msg("submit.agentic_ide.resize")}
            aria-valuemin={Math.round(chatMin * 100)}
            aria-valuemax={Math.round(chatMax * 100)}
            aria-valuenow={Math.round(share * 100)}
            tabIndex={0}
            onPointerDown={startDrag}
            onKeyDown={nudge}
            className="relative w-px shrink-0 cursor-col-resize bg-border/70 outline-none after:absolute after:inset-y-0 after:-inset-x-1.5 after:content-[''] hover:bg-primary/50 focus-visible:bg-primary"
          />
        )}
        <section
          aria-label={msg("submit.agentic_ide.pane_tab")}
          inert={!showPane}
          onTransitionEnd={(e) => {
            if (e.target === e.currentTarget && !showPane) setPaneGone(true);
          }}
          className={cn(
            "relative flex min-w-0 flex-1 justify-end overflow-hidden",
            tabs ? !showPane && "hidden" : cn("transition-opacity", ease),
            !tabs && !showPane && "opacity-0",
          )}
        >
          <div
            className={cn(
              "h-full min-w-0 flex-1 shrink-0",
              widthEase,
              !tabs && paneGone && "hidden",
            )}
            style={paneWidth ? { width: paneWidth, flex: "none" } : undefined}
          >
            {pane}
          </div>
        </section>
      </div>
      <FileDialog
        shown={linked && link ? { ...linked, line: link.line } : null}
        file={linkedFile}
        treeFailed={unresolved !== null && treeFailed}
        target={link && fileTarget(link.raw, link.from)}
        links={dialogLinks}
        onOpenInPanel={
          linkedPath !== null && link && known.has(linkedPath)
            ? () => {
                setLink(null);
                showInPanel(linkedPath, link.line);
              }
            : null
        }
        onClose={() => setLink(null)}
      />
    </div>
  );
}
