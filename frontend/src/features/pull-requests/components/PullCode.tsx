"use client";

import * as React from "react";

import { Caret, Counts, DiffView, FileGlyph, PathLabel } from "@/features/submit/diff";
import { EmptyState } from "@/shared/ui/empty-state";
import { CheckCircle } from "@/shared/ui/icons";
import { IconAction } from "@/shared/ui/repo-item";
import { cn } from "@/shared/lib/utils";
import { text } from "../text";
import type { DraftComment, PullDetail, PullFile, PullThread } from "../types";
import { Thread } from "./PullActivity";

interface CodeProps {
  detail: PullDetail;
  drafts: DraftComment[];
  setDrafts: (next: DraftComment[]) => void;
  onViewed: (path: string, viewed: boolean) => void;
  onReply: (thread: string, body: string) => Promise<boolean>;
  onResolve: (thread: string, resolved: boolean) => void;
}

export function PullCode({ detail, ...props }: CodeProps) {
  const { files } = detail;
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
          />
        ))}
      </div>
    </div>
  );
}

function FilePart({
  file,
  threads,
  drafts,
  setDrafts,
  onViewed,
  onReply,
  onResolve,
}: Omit<CodeProps, "detail"> & { file: PullFile; threads: PullThread[] }) {
  const viewed = file.viewed === "yes";
  const [open, setOpen] = React.useState(!viewed);
  const parts = React.useMemo(
    () =>
      (file.hunks ?? []).map((lines) => ({
        lines,
        file: { path: file.path, before: "", after: lines.map((line) => line.text).join("\n") },
      })),
    [file],
  );
  const own = drafts.filter((draft) => draft.path === file.path);
  return (
    <section className="border-b border-border/70">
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
      </div>
      {open && (
        <div>
          {!file.hunks && (
            <p className="px-4 py-3 text-xs text-muted-foreground">{text("no_lines")}</p>
          )}
          <div className="overflow-x-auto">
            {parts.map((part, n) => (
              <React.Fragment key={n}>
                {n > 0 && <div aria-hidden className="h-2 bg-muted/80" />}
                <DiffView
                  file={part.file}
                  lines={part.lines}
                  foldable={false}
                  ranges
                  comments={own}
                  onComment={(comment) =>
                    setDrafts([...drafts, { ...comment, id: crypto.randomUUID() }])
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
                <Thread key={thread.id} thread={thread} onReply={onReply} onResolve={onResolve} />
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
