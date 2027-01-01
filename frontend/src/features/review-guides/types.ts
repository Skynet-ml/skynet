import type { DiffLine } from "@/features/submit/diff";

/** One changed file of the pull request. `hunks` is null when there are no lines to show. */
export interface GuideFile {
  path: string;
  additions: number;
  deletions: number;
  hunks: DiffLine[][] | null;
}

export type AttentionKind = "tradeoff" | "contract" | "product" | "risk" | "accessibility";

/** A range of lines that the guide shows; `old` ranges are lines that the change removes. */
export interface GuideExcerpt {
  path: string;
  side: "new" | "old";
  start: number;
  end: number;
  caption: string | null;
}

export interface GuideStop {
  id: string;
  title: string;
  summary: string;
  /** A call that only a maintainer can make. */
  attention: { kind: AttentionKind; note: string } | null;
  excerpts: GuideExcerpt[];
  /** Files of this stop that are not worth an excerpt, such as mechanical changes. */
  files: Array<{ path: string; note: string | null }>;
  notes: Array<{ path: string; line: number; title: string; body: string }>;
  questions: string[];
}

export interface Guide {
  /** The commit that the guide describes. */
  head: string;
  writtenAt: string;
  /** The name of the CLI that wrote it. */
  writer: string;
  stops: GuideStop[];
}

/** The work on a guide for the commit `head`. */
export type GuideRun =
  | { status: "running"; head: string; startedAt: string; activity: string | null }
  | { status: "failed"; head: string; detail: string };

/** Where the user is in the guide. The caller keeps it, so it stays when the tab closes. */
export interface GuideProgress {
  at: number;
  read: string[];
}

/** A line comment that waits for the review of the user. */
export interface GuideDraft {
  id: string;
  path: string;
  line: number;
  endLine?: number;
  text: string;
}

/** Takes the new notes, or a change of the ones that wait at that moment. */
export type SetGuideDrafts = (next: GuideDraft[] | ((now: GuideDraft[]) => GuideDraft[])) => void;

/** What goes to a chat: a question about a stop, or notes on its lines. */
export interface GuideQuestion {
  stop: GuideStop;
  question: string | null;
  notes: GuideDraft[];
}
