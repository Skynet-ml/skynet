"use client";

import { useState } from "react";
import { toast } from "react-toastify";
import type { GuideSlot } from "@/features/pull-requests";
import {
  ReviewGuide,
  type Guide,
  type GuideProgress,
  type GuideRun,
  type GuideStop,
} from "@/features/review-guides";
import samples from "./sample-guides.json";

export type GuideCase = "none" | "writing" | "failed" | "ready" | "stale";

const STORE = "src/session/store.ts";
const START = "src/main/start.ts";
const PARTS: Array<Pick<GuideStop, "excerpts" | "files"> & { kind?: "risk" | "tradeoff" }> = [
  { excerpts: [], files: [] },
  {
    kind: "risk",
    excerpts: [{ path: STORE, side: "new", start: 3, end: 6, caption: null }],
    files: [],
  },
  {
    kind: "tradeoff",
    excerpts: [{ path: STORE, side: "new", start: 19, end: 21, caption: null }],
    files: [],
  },
  { excerpts: [{ path: START, side: "new", start: 8, end: 11, caption: null }], files: [] },
  {
    excerpts: [],
    files: [
      { path: "assets/session-icon.png", note: null },
      { path: START, note: null },
    ],
  },
];

function sampleStops(words: typeof samples.en): GuideStop[] {
  return PARTS.map(({ kind, excerpts, files }, n) => {
    const stop = words.stops[n];
    return {
      id: `stop-${n}`,
      title: stop?.title ?? "",
      summary: stop?.summary ?? "",
      attention: kind && stop?.note ? { kind, note: stop.note } : null,
      excerpts: excerpts.map((excerpt) => ({ ...excerpt, caption: stop?.caption || null })),
      files: files.map((file, i) => ({ ...file, note: stop?.files?.[i] ?? null })),
      notes: (stop?.notes ?? []).map((note) => ({ ...note, path: STORE, line: 5 })),
      questions: stop?.questions ?? [],
    };
  });
}

interface Entry {
  guide: Guide | null;
  run: GuideRun | null;
  progress: GuideProgress;
}

const HEAD = "new";
const WRITER = "Claude Code";

/** Guides in memory, one for each pull request. "Write guide" is ready after four seconds. */
export function useSampleGuides(he: boolean, now: number, caseOf: (id: string) => GuideCase) {
  const words = samples[he ? "he" : "en"];
  const [entries, setEntries] = useState<Record<string, Entry>>({});
  const at = (minutes: number) => new Date(now - minutes * 60_000).toISOString();
  const written = (head: string, writtenAt: string): Guide => ({
    head,
    writtenAt,
    writer: WRITER,
    stops: sampleStops(words),
  });
  const first = (id: string): Entry => {
    const start = caseOf(id);
    const run: Partial<Record<GuideCase, GuideRun>> = {
      writing: { status: "running", head: HEAD, startedAt: at(1), activity: words.activity },
      failed: { status: "failed", head: HEAD, detail: words.detail },
    };
    return {
      guide:
        start === "ready" || start === "stale"
          ? written(start === "stale" ? "old" : HEAD, at(120))
          : null,
      run: run[start] ?? null,
      progress: { at: 1, read: ["stop-0"] },
    };
  };

  const slot: GuideSlot = ({ pull: { id }, detail, drafts, setDrafts, openReview }) => {
    const entry = entries[id] ?? first(id);
    const change = (next: Partial<Entry>) =>
      setEntries((all) => ({ ...all, [id]: { ...(all[id] ?? first(id)), ...next } }));
    return (
      <ReviewGuide
        {...entry}
        head={HEAD}
        files={detail.files}
        writer={WRITER}
        onProgress={(progress) => change({ progress })}
        drafts={drafts}
        setDrafts={setDrafts}
        onWrite={() => {
          const startedAt = new Date().toISOString();
          change({ run: { status: "running", head: HEAD, startedAt, activity: words.activity } });
          setTimeout(
            () =>
              change({
                guide: written(HEAD, new Date().toISOString()),
                run: null,
                progress: { at: 0, read: [] },
              }),
            4000,
          );
        }}
        onAsk={() => toast.success(words.asked)}
        onSettings={() => toast.info(words.settings)}
        onReview={openReview}
      />
    );
  };
  return slot;
}
