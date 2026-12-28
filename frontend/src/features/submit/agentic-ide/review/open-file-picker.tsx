"use client";

import * as React from "react";
import { Dialog as DialogPrimitive } from "radix-ui";

import type { FilePickerProps } from "@/features/artifacts";
import type { Wait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { MagnifyingGlass } from "@/shared/ui/icons";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";

import { baseName, dirName, fuzzyScore, statusOf, type RepoFile } from "./lib";
import { FileCounts, FileGlyph, PathLabel, StatusLetter, TreeLoading } from "./parts";

// A large repository has thousands of files; the list renders its best matches only.
const LIMIT = 200;

const byName = (x: RepoFile, y: RepoFile) =>
  baseName(x.path).localeCompare(baseName(y.path)) || dirName(x.path).localeCompare(dirName(y.path));

/** The pane's Open file picker: changed files first, then every file, with fuzzy search. */
export function OpenFilePicker({
  files,
  open,
  onOpenChange,
  onPick,
  treeLoading = false,
  treeWait = null,
}: FilePickerProps & {
  files: readonly RepoFile[];
  /** The repository's files still load; `files` holds the draft's only. */
  treeLoading?: boolean;
  treeWait?: Wait | null;
}) {
  const [query, setQuery] = React.useState("");
  const [cursor, setCursor] = React.useState(0);
  const list = React.useRef<HTMLDivElement>(null);

  // A query ranks every file by its name, then its path; with no query the changed files lead.
  // It sorts only while open: the files change on every keystroke in the editor.
  const groups = React.useMemo(() => {
    if (!open) return { changed: [], rest: [] };
    if (query.trim()) {
      const ranked = files
        .map((f) => ({ f, score: fuzzyScore(query, baseName(f.path)) || fuzzyScore(query, f.path) }))
        .filter((m) => m.score > 0)
        .sort((x, y) => y.score - x.score)
        .slice(0, LIMIT)
        .map((m) => m.f);
      return { changed: [], rest: ranked };
    }
    const changed = files.filter((f) => statusOf(f) !== "unchanged").sort(byName);
    const rest = files.filter((f) => statusOf(f) === "unchanged").sort(byName);
    return { changed, rest: rest.slice(0, Math.max(LIMIT - changed.length, 0)) };
  }, [open, files, query]);
  const rows = [...groups.changed, ...groups.rest];

  React.useEffect(() => {
    if (!open) return;
    setQuery("");
    setCursor(0);
  }, [open]);
  React.useEffect(() => setCursor(0), [query]);
  React.useEffect(() => {
    list.current?.querySelector(`[data-row="${cursor}"]`)?.scrollIntoView({ block: "nearest" });
  }, [cursor]);

  const pick = (path: string | undefined) => {
    if (path) onPick(path);
  };
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!rows.length) return;
      const step = e.key === "ArrowDown" ? 1 : -1;
      setCursor((c) => (c + step + rows.length) % rows.length);
    } else if (e.key === "Enter") {
      e.preventDefault();
      pick(rows[cursor]?.path);
    }
  };

  const label = msg("submit.agentic_ide.review.open_file");
  const heading = (text: string) => (
    <p className="px-2 pb-1 pt-2 text-[11px] font-medium text-muted-foreground">{text}</p>
  );
  const row = (f: RepoFile, i: number) => {
    const status = statusOf(f);
    return (
      <button
        key={f.path}
        type="button"
        role="option"
        aria-selected={i === cursor}
        data-row={i}
        onClick={() => pick(f.path)}
        onMouseMove={() => setCursor(i)}
        className={cn(
          "flex h-8 w-full shrink-0 items-center gap-2 rounded-lg px-2 text-start text-[13px]",
          i === cursor && "bg-accent",
        )}
      >
        <FileGlyph path={f.path} />
        <PathLabel path={f.path} className="text-[12.5px]" />
        {status !== "unchanged" && (
          <span className="ms-auto flex items-center gap-2">
            <FileCounts file={f} />
            <StatusLetter status={status} />
          </span>
        )}
      </button>
    );
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        showCloseButton={false}
        aria-describedby={undefined}
        // A phone gets the whole screen; a wide screen gets a palette near the top, as in VS Code.
        className={cn(
          "flex flex-col gap-0 overflow-hidden p-0",
          "max-sm:inset-0 max-sm:h-dvh max-sm:max-h-none max-sm:max-w-none max-sm:rounded-none max-sm:border-0",
          "sm:max-h-[min(28rem,70dvh)] sm:max-w-[min(36rem,92vw)]",
        )}
        style={{ zIndex: 50, top: "max(12dvh, 3rem)", left: "50%", translate: "-50% 0" }}
        onKeyDown={onKeyDown}
      >
        <DialogPrimitive.Title className="sr-only">{label}</DialogPrimitive.Title>
        <label className="flex h-12 shrink-0 items-center gap-2.5 border-b border-border/60 px-4 text-muted-foreground">
          <MagnifyingGlass className="size-4 shrink-0" aria-hidden />
          <input
            autoFocus
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={msg("submit.agentic_ide.review.jump_placeholder")}
            aria-label={label}
            dir="ltr"
            className="min-w-0 flex-1 bg-transparent text-[0.9rem] text-foreground outline-none placeholder:text-muted-foreground"
          />
        </label>
        <div ref={list} role="listbox" aria-label={label} className="ide-scroll min-h-0 flex-1 overflow-y-auto edge-fade-y p-1.5">
          {groups.changed.length > 0 && heading(msg("submit.agentic_ide.review.changed_files"))}
          {groups.changed.map((f, i) => row(f, i))}
          {groups.changed.length > 0 && groups.rest.length > 0 && heading(msg("submit.agentic_ide.review.all_files"))}
          {groups.rest.map((f, i) => row(f, groups.changed.length + i))}
          {treeLoading && <TreeLoading wait={treeWait} />}
          {!rows.length && !treeLoading && (
            <p className="px-2 py-2 text-[12.5px] text-muted-foreground">
              {msg("submit.agentic_ide.review.no_matching")}
            </p>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
