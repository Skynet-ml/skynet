"use client";

import * as React from "react";

import { useWait } from "@/shared/hooks/use-wait";
import {
  localFolderFile,
  localFolderTree,
  searchLocalFolder,
  type FolderMatch,
  type GithubFileResponse,
} from "@/shared/lib/api";
import { ADD_TO_CHAT_EVENT, FileTabsContext } from "@/shared/lib/file-tabs";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { pathToken } from "@/shared/ui/agent/file-mentions";
import { ArrowsClockwise, ChatText } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { RowsSkeleton } from "@/shared/ui/rows-skeleton";
import { SearchInput } from "@/shared/ui/search-input";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { WaitProgress } from "@/shared/ui/wait-progress";

import { CodeEditor } from "./editor";
import { buildTree } from "./lib";
import { FileGlyph, FileTree, PathLabel, TreeLoading } from "./parts";

const MAX_NAMES = 200;
/** Typing pauses this long before the search of the file texts starts. */
const SEARCH_DELAY_MS = 250;

const ICON_BUTTON =
  "grid size-7 shrink-0 place-items-center text-muted-foreground transition-colors hover:bg-accent hover:text-foreground";

type Read = { path: string; line: number | null };

/**
 * The files of a local chat's folder: the tree, a search in names and texts, and one file to read.
 * It is read-only, because the agent writes the files and the person has an editor for the rest.
 *
 * Args:
 *   folder: The folder the chat works in; for a chat with a worktree, the worktree's folder.
 */
export function LocalFiles({ folder }: { folder: string }) {
  // A new folder starts from nothing: no file or search of the last one stays.
  return <Files key={folder} folder={folder} />;
}

function Files({ folder }: { folder: string }) {
  const [paths, setPaths] = React.useState<string[] | null>(null);
  const [treeFailed, setTreeFailed] = React.useState(false);
  const [query, setQuery] = React.useState("");
  const [found, setFound] = React.useState<{
    query: string;
    matches: FolderMatch[];
    truncated: boolean;
    failed?: boolean;
  } | null>(null);
  const [selected, setSelected] = React.useState<Read | null>(null);
  const [file, setFile] = React.useState<GithubFileResponse | null>(null);
  const [fileFailed, setFileFailed] = React.useState(false);
  const [round, setRound] = React.useState(0);
  const refresh = () => {
    setTreeFailed(false);
    setFileFailed(false);
    setRound((now) => now + 1);
  };

  React.useEffect(() => {
    let gone = false;
    localFolderTree(folder)
      .then((tree) => {
        if (!gone) setPaths(tree.entries.map((entry) => entry.path));
      })
      .catch(() => {
        if (!gone) setTreeFailed(true);
      });
    return () => {
      gone = true;
    };
  }, [folder, round]);

  const path = selected?.path ?? null;
  React.useEffect(() => {
    if (path === null) return;
    let gone = false;
    localFolderFile(folder, path)
      .then((read) => {
        if (!gone) setFile(read);
      })
      .catch(() => {
        if (!gone) setFileFailed(true);
      });
    return () => {
      gone = true;
    };
  }, [folder, path, round]);

  const needle = query.trim();
  const searches = needle.length >= 2;
  React.useEffect(() => {
    if (!searches) return;
    const read = new AbortController();
    const timer = setTimeout(() => {
      searchLocalFolder(folder, needle, read.signal)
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
  }, [folder, needle, searches, round]);

  const root = React.useMemo(
    () => buildTree((paths ?? []).map((each) => ({ path: each, before: "", after: "", existed: true }))),
    [paths],
  );
  const names = React.useMemo(() => {
    const low = needle.toLowerCase();
    return low ? (paths ?? []).filter((each) => each.toLowerCase().includes(low)) : [];
  }, [paths, needle]);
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
        : shown && shown.text === null
          ? msg("submit.agentic_ide.review.issue.unreadable")
          : null;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center gap-1 border-b border-border p-1.5">
        <SearchInput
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
        ) : paths.length === 0 ? (
          <p role="status" className="px-2 py-1.5 text-sm text-muted-foreground">
            {msg("artifacts.local_files.empty")}
          </p>
        ) : (
          <FileTree root={root} selected={path} onSelect={(next) => read(next)} />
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
          ) : shown ? (
            <div dir="ltr" className="min-h-0 flex-1 overflow-auto">
              <CodeEditor
                path={path}
                base={shown.text ?? ""}
                value={shown.text ?? ""}
                onChange={() => {}}
                readOnly
                review={false}
                mark={selected?.line ? { line: selected.line } : null}
              />
            </div>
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

/**
 * The folder's files while no file tab is open. The review pane stays mounted
 * under it, because it is what opens the file that a chat link names.
 */
export function LocalFilesView({
  folder,
  children,
}: {
  folder: string;
  children: React.ReactNode;
}) {
  const open = (React.useContext(FileTabsContext)?.view ?? null) !== null;
  return (
    <>
      <div className={cn("h-full min-h-0", !open && "hidden")}>{children}</div>
      <div className={cn("h-full min-h-0", open && "hidden")}>
        <LocalFiles key={folder} folder={folder} />
      </div>
    </>
  );
}
