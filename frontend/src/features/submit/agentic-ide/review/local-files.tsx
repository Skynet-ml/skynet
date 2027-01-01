"use client";

import * as React from "react";

import { engineMsg } from "@/features/local-engine/files";
import {
  engineFiles,
  type FileSource,
  type IgnoredEntry,
  type ProjectFile,
} from "@/features/local-engine/project-files";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { useWait } from "@/shared/hooks/use-wait";
import {
  localFolderFile,
  localFolderTree,
  searchLocalFolder,
  type FolderMatch,
} from "@/shared/lib/api";
import { ADD_TO_CHAT_EVENT, FILE_SEARCH_EVENT, FileTabsContext, takeFileSearch } from "@/shared/lib/file-tabs";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { pathToken } from "@/shared/ui/agent/file-mentions";
import { ArrowsClockwise, ChatText, FileMagnifyingGlass, FloppyDisk } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { RowsSkeleton } from "@/shared/ui/rows-skeleton";
import { SearchInput } from "@/shared/ui/search-input";
import { BusyLabel } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { WaitProgress } from "@/shared/ui/wait-progress";

import { CodeEditor } from "./editor";
import { buildTree } from "./lib";
import { OpenFilePicker } from "./open-file-picker";
import { FileGlyph, FileTree, PathLabel, TreeLoading } from "./parts";

const MAX_NAMES = 200;
/** Typing pauses this long before the search of the file texts starts. */
const SEARCH_DELAY_MS = 250;

const ICON_BUTTON =
  "grid size-7 shrink-0 place-items-center text-muted-foreground transition-colors hover:bg-accent hover:text-foreground";

type Read = { path: string; line: number | null };

/** The files of a folder that no engine chat works in: only to read. */
const folderFiles = (folder: string): FileSource => ({
  tree: () => localFolderTree(folder),
  ignored: null,
  read: async (path) => ({ ...(await localFolderFile(folder, path)), revision: null, media: null }),
  search: (text, signal) => searchLocalFolder(folder, text, signal),
  save: null,
});

/** The folders that hold a path, from the root down. */
const parentsOf = (path: string) =>
  path
    .split("/")
    .slice(0, -1)
    .map((_, n, parts) => parts.slice(0, n + 1).join("/"));

interface Draft {
  text: string;
  /** The version that the person started from. */
  revision: string;
}
// Another file, tab or chat closes the editor; the text that is not saved must be there after it.
const drafts = new Map<string, Draft>();
// The files whose save runs. A file that opens again during its save must know of it.
const saves = new Set<string>();
// A save can end in an editor that is closed, while a new editor shows the same file.
const draftReaders = new Set<() => void>();
const readDrafts = (reader: () => void) => {
  draftReaders.add(reader);
  return () => void draftReaders.delete(reader);
};
// Why the last save of a file failed. The person can have another file open at that moment.
const saveErrors = new Map<string, string>();
// The open file views. A save can end after its own view closed, while a new view shows the same file.
const fileViews = new Set<(draftKey: string, file: ProjectFile) => void>();

/**
 * The files of a local chat's folder: the tree, a search in names and texts, and one file to read.
 * A chat of the local engine can also change a text file and save it. Any other folder is read-only.
 *
 * Args:
 *   folder: The folder the chat works in; for a chat with a worktree, the worktree's folder.
 *   engineChatId: The chat, when the local engine runs it.
 */
export function LocalFiles({
  folder,
  engineChatId = null,
}: {
  folder: string;
  engineChatId?: string | null;
}) {
  // A new folder or chat starts from nothing: no file or search of the last one stays.
  return <Files key={`${engineChatId ?? ""}\n${folder}`} folder={folder} chatId={engineChatId} />;
}

function Files({ folder, chatId }: { folder: string; chatId: string | null }) {
  const source = React.useMemo(
    () => (chatId ? engineFiles(chatId) : folderFiles(folder)),
    [chatId, folder],
  );
  const [paths, setPaths] = React.useState<string[] | null>(null);
  const [treeFailed, setTreeFailed] = React.useState(false);
  const [query, setQuery] = React.useState("");
  const searchRef = React.useRef<HTMLInputElement>(null);
  React.useEffect(() => {
    // The pane shows this view a moment after the ask, and a hidden field takes no focus.
    const take = () => {
      if (takeFileSearch()) requestAnimationFrame(() => searchRef.current?.focus());
    };
    take();
    window.addEventListener(FILE_SEARCH_EVENT, take);
    return () => window.removeEventListener(FILE_SEARCH_EVENT, take);
  }, []);
  const [found, setFound] = React.useState<{
    query: string;
    matches: FolderMatch[];
    truncated: boolean;
    ignored?: readonly string[];
    failed?: boolean;
  } | null>(null);
  const [selected, setSelected] = React.useState<Read | null>(null);
  const [file, setFile] = React.useState<ProjectFile | null>(null);
  const [fileFailed, setFileFailed] = React.useState(false);
  const [round, setRound] = React.useState(0);
  const [picking, setPicking] = React.useState(false);
  const [ignored, setIgnored] = React.useState<ReadonlyMap<string, readonly IgnoredEntry[]>>(
    () => new Map(),
  );
  const [waits, setWaits] = React.useState<ReadonlyMap<string, "loading" | "failed">>(
    () => new Map(),
  );
  // The last read of each folder: a refresh can start while an older read is open.
  const reads = React.useRef(new Map<string, object>());
  const loadIgnored = React.useCallback(
    (folder: string) => {
      if (!source.ignored) return;
      const read = {};
      reads.current.set(folder, read);
      const settle = (state: "loading" | "failed" | null) =>
        setWaits((now) => {
          const next = new Map(now);
          if (state) next.set(folder, state);
          else next.delete(folder);
          return next;
        });
      settle("loading");
      source.ignored(folder).then(
        (entries) => {
          if (reads.current.get(folder) !== read) return;
          setIgnored((now) => new Map(now).set(folder, entries));
          settle(null);
        },
        () => {
          if (reads.current.get(folder) === read) settle("failed");
        },
      );
    },
    [source],
  );
  const refresh = () => {
    setTreeFailed(false);
    setFileFailed(false);
    setRound((now) => now + 1);
  };

  React.useEffect(() => {
    let gone = false;
    source
      .tree()
      .then((tree) => {
        if (!gone) setPaths(tree.entries.map((entry) => entry.path));
      })
      .catch(() => {
        if (!gone) setTreeFailed(true);
      });
    return () => {
      gone = true;
    };
  }, [source, round]);

  React.useEffect(() => {
    for (const folder of new Set(["", ...reads.current.keys()])) loadIgnored(folder);
  }, [loadIgnored, round]);

  const path = selected?.path ?? null;
  const keyOf = React.useCallback(
    (each: string) => `${chatId ?? folder}\n${each}`,
    [chatId, folder],
  );
  React.useEffect(() => {
    if (path === null) return;
    let gone = false;
    // A read that started before a save ended is older than the save.
    let written: ProjectFile | null = null;
    const take = (key: string, next: ProjectFile) => {
      if (key !== keyOf(next.path)) return;
      if (next.path === path) written = next;
      // A save can end after the person opened another file.
      setFile((now) => (now?.path === next.path ? next : now));
    };
    fileViews.add(take);
    source
      .read(path)
      .then((read) => {
        if (!gone) setFile(written ?? read);
      })
      .catch(() => {
        if (!gone) setFileFailed(true);
      });
    return () => {
      gone = true;
      fileViews.delete(take);
    };
  }, [source, path, keyOf, round]);

  const needle = query.trim();
  const searches = needle.length >= 2;
  React.useEffect(() => {
    if (!searches) return;
    const read = new AbortController();
    const timer = setTimeout(() => {
      source
        .search(needle, read.signal)
        .then((answer) => {
          if (!read.signal.aborted) setFound({ query: needle, ...answer });
        })
        .catch(() => {
          if (!read.signal.aborted)
            setFound({ query: needle, matches: [], truncated: false, failed: true });
        });
    }, SEARCH_DELAY_MS);
    return () => {
      clearTimeout(timer);
      read.abort();
    };
  }, [source, needle, searches, round]);

  // A level stays known after its folder left the tree, so only what the root still reaches shows.
  const hidden = React.useMemo(() => {
    const all = [...ignored.values()].flat();
    const folders = new Set(all.filter((each) => each.kind === "directory").map((each) => each.path));
    const tracked = new Set((paths ?? []).flatMap((each) => parentsOf(each)));
    return all.filter((each) =>
      parentsOf(each.path).every((parent) => folders.has(parent) || tracked.has(parent)),
    );
  }, [ignored, paths]);
  const hiddenPaths = React.useMemo(() => new Set(hidden.map((each) => each.path)), [hidden]);
  const files = React.useMemo(
    () =>
      [
        ...new Set([
          ...(paths ?? []),
          ...hidden.filter((each) => each.kind === "file").map((each) => each.path),
        ]),
      ].map((each) => ({ path: each, before: "", after: "", existed: true })),
    [paths, hidden],
  );
  const root = React.useMemo(
    () =>
      buildTree(
        files,
        hidden.filter((each) => each.kind === "directory").map((each) => each.path),
      ),
    [files, hidden],
  );
  const alsoFound = found?.query === needle ? found.ignored : undefined;
  const names = React.useMemo(() => {
    const low = needle.toLowerCase();
    if (!low) return [];
    const known = files.map((each) => each.path).filter((each) => each.toLowerCase().includes(low));
    return [...new Set([...known, ...(alsoFound ?? [])])];
  }, [files, alsoFound, needle]);
  const texts = searches && found?.query === needle ? found : null;
  const searching = searches && !texts;
  const shown = file?.path === path ? file : null;
  const treeWait = useWait({
    key: "local-files-tree",
    active: paths === null && !treeFailed,
    failed: treeFailed,
    typicalMs: 1000,
  });
  const fileWait = useWait({
    key: "local-files-file",
    active: path !== null && !shown && !fileFailed,
    subject: path,
    failed: fileFailed,
    typicalMs: 500,
  });

  const read = (next: string, line: number | null = null) => {
    setFileFailed(false);
    // The same path starts no read by itself.
    if (fileFailed && next === path) setRound((now) => now + 1);
    setSelected({ path: next, line });
  };
  const row = (each: string, line: number | null, children: React.ReactNode) => (
    <button
      key={`${each}:${line ?? ""}`}
      type="button"
      onClick={() => read(each, line)}
      aria-current={selected?.path === each && selected.line === line ? "true" : undefined}
      className={cn(
        "flex w-full min-w-0 items-center gap-1.5 px-2 py-1 text-start text-[13px] transition-colors hover:bg-accent/60",
        selected?.path === each && selected.line === line && "bg-accent",
      )}
    >
      {children}
    </button>
  );
  const issue = shown?.missing
    ? msg("submit.agentic_ide.review.issue.missing")
    : shown?.binary
      ? msg("submit.agentic_ide.review.issue.binary")
      : shown?.too_large
        ? msg("submit.agentic_ide.review.issue.too_large")
        : shown && shown.text === null && !shown.media
          ? msg("submit.agentic_ide.review.issue.unreadable")
          : null;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center gap-1 border-b border-border p-1.5">
        <SearchInput
          ref={searchRef}
          size="sm"
          className="min-w-0 flex-1"
          value={query}
          busy={searching}
          busyName="local-files-search"
          onClear={() => setQuery("")}
          onChange={(event) => setQuery(event.target.value)}
          placeholder={msg("artifacts.local_files.search")}
          aria-label={msg("artifacts.local_files.search")}
        />
        <TooltipButton tooltip={msg("submit.agentic_ide.review.jump_to_file")}>
          <button
            type="button"
            className={ICON_BUTTON}
            aria-label={msg("submit.agentic_ide.review.jump_to_file")}
            onClick={() => setPicking(true)}
          >
            <FileMagnifyingGlass className="size-3.5" aria-hidden="true" />
          </button>
        </TooltipButton>
        <TooltipButton tooltip={msg("artifacts.local_files.refresh")}>
          <button
            type="button"
            className={ICON_BUTTON}
            aria-label={msg("artifacts.local_files.refresh")}
            onClick={refresh}
          >
            <ArrowsClockwise className="size-3.5" aria-hidden="true" />
          </button>
        </TooltipButton>
      </div>
      <OpenFilePicker
        files={files}
        open={picking}
        onOpenChange={setPicking}
        onPick={(next) => {
          setPicking(false);
          read(next);
        }}
        treeLoading={paths === null && !treeFailed}
        treeWait={treeWait}
      />
      <div
        className={cn("min-h-0 overflow-y-auto p-1", path === null ? "flex-1" : "h-2/5 shrink-0")}
      >
        {treeFailed ? (
          <div className="flex flex-col items-start gap-2 p-3">
            <p role="alert" className="text-sm text-muted-foreground">
              {msg("artifacts.local_files.load_failed")}
            </p>
            <Button variant="outline" size="xs" onClick={refresh}>
              {msg("artifacts.retry")}
            </Button>
          </div>
        ) : paths === null ? (
          <TreeLoading wait={treeWait} />
        ) : needle ? (
          <>
            {names.slice(0, MAX_NAMES).map((each) =>
              row(
                each,
                null,
                <>
                  <FileGlyph path={each} />
                  <PathLabel path={each} />
                </>,
              ),
            )}
            {texts && texts.matches.length > 0 && (
              <h3 className="px-2 pt-2 pb-1 text-xs! font-medium! text-muted-foreground">
                {msg("artifacts.local_files.in_files")}
              </h3>
            )}
            {texts?.matches.map((match) =>
              row(
                match.path,
                match.line,
                <span className="flex min-w-0 flex-1 flex-col">
                  <bdi dir="ltr" className="truncate text-xs text-muted-foreground">
                    {match.path}:{match.line}
                  </bdi>
                  <bdi dir="ltr" className="truncate font-mono text-xs">
                    {match.text.trim()}
                  </bdi>
                </span>,
              ),
            )}
            {(names.length > MAX_NAMES || texts?.truncated) && (
              <p className="px-2 py-1.5 text-xs text-muted-foreground">
                {msg("artifacts.local_files.more")}
              </p>
            )}
            {texts?.failed ? (
              <p role="alert" className="px-2 py-1.5 text-sm text-muted-foreground">
                {msg("artifacts.local_files.search_failed")}
              </p>
            ) : (
              names.length === 0 &&
              !searching &&
              !texts?.matches.length && (
                <p role="status" className="px-2 py-1.5 text-sm text-muted-foreground">
                  {msg("app.shell.search.no_matches")}
                </p>
              )
            )}
          </>
        ) : files.length === 0 && hidden.length === 0 ? (
          <p role="status" className="px-2 py-1.5 text-sm text-muted-foreground">
            {msg("artifacts.local_files.empty")}
          </p>
        ) : (
          <>
            <FileTree
              root={root}
              selected={path}
              onSelect={(next) => read(next)}
              ignored={hiddenPaths}
              onOpenFolder={loadIgnored}
              waits={waits}
            />
            {waits.get("") === "failed" && (
              <p role="alert" className="px-2 py-1.5 text-xs text-muted-foreground">
                {msg("artifacts.local_files.ignored_failed")}
              </p>
            )}
          </>
        )}
      </div>
      {path !== null && (
        <div className="flex min-h-0 flex-1 flex-col border-t border-border">
          <div className="flex items-center gap-1.5 border-b border-border px-2 py-1 text-[13px]">
            <FileGlyph path={path} />
            <PathLabel path={path} className="min-w-0 flex-1" />
            <TooltipButton tooltip={msg("artifacts.local_files.add_to_chat")}>
              <button
                type="button"
                className={ICON_BUTTON}
                aria-label={formatMsg("artifacts.local_files.add_file_to_chat", { path })}
                onClick={() =>
                  window.dispatchEvent(
                    new CustomEvent(ADD_TO_CHAT_EVENT, { detail: pathToken(path) }),
                  )
                }
              >
                <ChatText className="size-3.5" aria-hidden="true" />
              </button>
            </TooltipButton>
          </div>
          {fileFailed ? (
            <div className="flex flex-col items-start gap-2 p-3">
              <p role="alert" className="text-sm text-muted-foreground">
                {msg("submit.agentic_ide.review.issue.unreadable")}
              </p>
              <Button variant="outline" size="xs" onClick={refresh}>
                {msg("artifacts.retry")}
              </Button>
            </div>
          ) : issue ? (
            <p className="p-3 text-sm text-muted-foreground">{issue}</p>
          ) : shown?.media ? (
            <MediaFile path={path} media={shown.media} />
          ) : shown ? (
            <FileText
              key={path}
              source={source}
              draftKey={keyOf(path)}
              file={shown}
              line={selected?.line ?? null}
            />
          ) : (
            <div className="relative">
              <RowsSkeleton rows={6} label={msg("artifacts.loading")} rowClassName="h-5 px-2" />
              <WaitProgress floating wait={fileWait} label={msg("artifacts.loading")} />
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function MediaFile({ path, media }: { path: string; media: NonNullable<ProjectFile["media"]> }) {
  return (
    <div className="grid min-h-0 flex-1 place-items-center overflow-auto p-3">
      {media.kind === "image" ? (
        <img src={media.url} alt={path} className="max-h-full max-w-full object-contain" />
      ) : media.kind === "video" ? (
        <video src={media.url} aria-label={path} controls className="max-h-full max-w-full" />
      ) : (
        <audio src={media.url} aria-label={path} controls className="w-full" />
      )}
    </div>
  );
}

/**
 * The text of one file. When the source can save, the person edits it here.
 *
 * A save never replaces a change that the agent made after the person opened the file:
 * the person first chooses between the two texts.
 */
function FileText({
  source,
  draftKey,
  file,
  line,
}: {
  source: FileSource;
  draftKey: string;
  file: ProjectFile;
  line: number | null;
}) {
  const draft = React.useSyncExternalStore(
    readDrafts,
    () => drafts.get(draftKey) ?? null,
    () => null,
  );
  const saving = React.useSyncExternalStore(
    readDrafts,
    () => saves.has(draftKey),
    () => false,
  );
  const error = React.useSyncExternalStore(
    readDrafts,
    () => saveErrors.get(draftKey) ?? null,
    () => null,
  );
  const { path, revision } = file;
  const saved = file.text ?? "";
  const maySave = usePairedMay("POST /local/engine/v1/files/save");
  const save = maySave ? source.save : undefined;
  const conflict = draft !== null && revision !== null && draft.revision !== revision;

  const keep = (next: Draft | null) => {
    if (next) drafts.set(draftKey, next);
    else {
      drafts.delete(draftKey);
      saveErrors.delete(draftKey);
    }
    for (const read of draftReaders) read();
  };
  const change = (text: string) => {
    const from = draft?.revision ?? revision;
    if (from === null) return;
    // During a save the disk gets a new text, so the old one is a change too.
    keep(!saving && text === saved && from === revision ? null : { text, revision: from });
  };
  const showFile = (next: ProjectFile) => {
    for (const view of fileViews) view(draftKey, next);
  };
  const write = async (over: string) => {
    if (!save || !draft) return;
    const { text } = draft;
    saves.add(draftKey);
    saveErrors.delete(draftKey);
    for (const read of draftReaders) read();
    try {
      const done = await save(path, text, over);
      // Typing goes on during a save, so only the text that reached the disk is done.
      const now = drafts.get(draftKey);
      keep(now && now.text !== text ? { text: now.text, revision: done.revision } : null);
      showFile({ ...file, text, revision: done.revision });
    } catch (failure) {
      const fresh = await source.read(path).catch(() => null);
      if (fresh?.revision && fresh.revision !== over) showFile(fresh);
      else
        saveErrors.set(
          draftKey,
          failure instanceof Error && failure.message
            ? failure.message
            : engineMsg("local_engine.files.save_failed"),
        );
    } finally {
      saves.delete(draftKey);
      for (const read of draftReaders) read();
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {draft && (
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-2 py-1.5 text-xs">
          <p role={conflict ? "alert" : "status"} className="min-w-0 flex-1 text-muted-foreground">
            {engineMsg(conflict ? "local_engine.files.changed" : "local_engine.files.not_saved")}
          </p>
          <Button variant="outline" size="xs" disabled={saving} onClick={() => keep(null)}>
            {engineMsg(conflict ? "local_engine.files.take_disk" : "local_engine.files.discard")}
          </Button>
          <Button
            size="xs"
            disabled={saving || revision === null}
            onClick={() => revision !== null && void write(revision)}
          >
            <BusyLabel busy={saving} name="local-files-save">
              <FloppyDisk aria-hidden="true" />
              {engineMsg(conflict ? "local_engine.files.keep_mine" : "local_engine.files.save")}
            </BusyLabel>
          </Button>
        </div>
      )}
      {error && (
        <p role="alert" className="px-2 py-1 text-xs text-destructive">
          {error}
        </p>
      )}
      <div dir="ltr" className="min-h-0 flex-1 overflow-auto">
        <CodeEditor
          path={path}
          base={saved}
          value={draft?.text ?? saved}
          onChange={change}
          readOnly={!save || revision === null}
          review={false}
          mark={line ? { line } : null}
        />
      </div>
    </div>
  );
}

/**
 * The folder's files while no file tab is open. The review pane stays mounted
 * under it, because it is what opens the file that a chat link names.
 */
export function LocalFilesView({
  folder,
  engineChatId = null,
  children,
}: {
  folder: string;
  engineChatId?: string | null;
  children: React.ReactNode;
}) {
  const open = (React.useContext(FileTabsContext)?.view ?? null) !== null;
  return (
    <>
      <div className={cn("h-full min-h-0", !open && "hidden")}>{children}</div>
      <div className={cn("h-full min-h-0", open && "hidden")}>
        <LocalFiles folder={folder} engineChatId={engineChatId} />
      </div>
    </>
  );
}
