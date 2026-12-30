"use client";

import * as React from "react";

import { Caret, Counts, DiffView, FileGlyph, PathLabel, type DiffLine } from "@/features/submit";
import { screenText } from "@/shared/lib/screen-texts";
import { cnGrid } from "@/shared/ui/disclosure";
import { excerptLines } from "../tour";
import type { GuideDraft, GuideExcerpt, GuideFile } from "../types";

const text = screenText("review_guides");

export interface DraftProps {
  drafts: GuideDraft[];
  setDrafts: (next: GuideDraft[]) => void;
}

/** Changed lines. The user can select some of them and leave a note. */
function Lines({
  path,
  lines,
  drafts,
  setDrafts,
}: { path: string; lines: DiffLine[] } & DraftProps) {
  const file = React.useMemo(
    () => ({ path, before: "", after: lines.map((line) => line.text).join("\n") }),
    [path, lines],
  );
  return (
    <div className="overflow-x-auto">
      <DiffView
        file={file}
        lines={lines}
        foldable={false}
        ranges
        comments={drafts.filter((draft) => draft.path === path)}
        onComment={(comment) => setDrafts([...drafts, { ...comment, id: crypto.randomUUID() }])}
        onRemoveComment={(id) => setDrafts(drafts.filter((draft) => draft.id !== id))}
        onEditComment={(id, body) =>
          setDrafts(drafts.map((draft) => (draft.id === id ? { ...draft, text: body } : draft)))
        }
      />
    </div>
  );
}

const PATH_ROW = "flex min-w-0 items-center gap-2 px-3 text-[12.5px]";

function Path({ path }: { path: string }) {
  return (
    <>
      <FileGlyph path={path} />
      <bdi dir="ltr" className="flex min-w-0 flex-1" title={path}>
        <PathLabel path={path} />
      </bdi>
    </>
  );
}

export function Excerpt({
  excerpt,
  file,
  ...draftProps
}: { excerpt: GuideExcerpt; file: GuideFile | undefined } & DraftProps) {
  const lines = React.useMemo(() => excerptLines(file, excerpt), [file, excerpt]);
  return (
    <figure className="flex min-w-0 flex-col gap-2">
      {excerpt.caption && (
        <figcaption dir="auto" className="text-sm text-pretty">
          {excerpt.caption}
        </figcaption>
      )}
      <div className="min-w-0 border border-border/70">
        <div className={`${PATH_ROW} min-h-9 border-b border-border/70 bg-muted/40`}>
          <Path path={excerpt.path} />
        </div>
        {lines.length ? (
          <Lines path={excerpt.path} lines={lines} {...draftProps} />
        ) : (
          <p className="px-3 py-3 text-xs text-muted-foreground">{text("no_lines")}</p>
        )}
      </div>
    </figure>
  );
}

/** A file without an excerpt. It opens to its whole change. */
export function StopFile({
  path,
  note,
  file,
  ...draftProps
}: { path: string; note: string | null; file: GuideFile | undefined } & DraftProps) {
  const [open, setOpen] = React.useState(false);
  const id = React.useId();
  return (
    <li className="border-b border-border/60 last:border-b-0">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen(!open)}
        className="flex w-full cursor-pointer flex-col gap-0.5 py-2 text-start transition-colors hover:bg-accent/55 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring max-lg:min-h-11"
      >
        <span className={`${PATH_ROW} w-full`}>
          <Caret open={open} />
          <Path path={path} />
          {file && <Counts added={file.additions} removed={file.deletions} className="shrink-0" />}
        </span>
        {note && (
          <span dir="auto" className="ps-9 pe-3 text-xs text-muted-foreground">
            {note}
          </span>
        )}
      </button>
      <div id={id} className={cnGrid(open)}>
        <div className="min-h-0 overflow-hidden">
          {open &&
            (file?.hunks ? (
              file.hunks.map((lines, n) => (
                <div key={n} className="border-t border-border/60">
                  <Lines path={path} lines={lines} {...draftProps} />
                </div>
              ))
            ) : (
              <p className="border-t border-border/60 px-3 py-3 text-xs text-muted-foreground">
                {text("no_lines")}
              </p>
            ))}
        </div>
      </div>
    </li>
  );
}
