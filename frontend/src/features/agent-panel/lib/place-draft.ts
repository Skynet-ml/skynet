import type { ChatChangedFile, ChatChanges } from "@/shared/lib/api";
import { quoteLine, type LineComment } from "@/shared/ui/agent/line-comments";

/** An answer of the changes route. Two answers have the same state only when no change of the files is known between them. */
export type Answer = ChatChanges & { state: number };

type Hunk = ChatChangedFile["hunks"][number];

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** The text on a line of the file as it is now, when a hunk shows that line. */
function textAt(hunk: Hunk, line: number): string | undefined {
  const rows = hunk.lines.filter((row) => row[0] !== "-");
  return rows[line - hunk.new_start]?.slice(1);
}

/** Keep what the user saw with a new draft comment: the diff of the file, and the draft's line in it. */
export function withOrigin(
  comment: LineComment,
  { card, answer, file }: { card: string; answer: Answer; file: ChatChangedFile },
): LineComment {
  const { line } = comment;
  const text = file.hunks.map((hunk) => textAt(hunk, line)).find((row) => row !== undefined) ?? "";
  const { commit, state } = answer;
  return { ...comment, quote: quoteLine(text), origin: { card, commit, state, file, line, text } };
}

/**
 * Find the draft's line in a newer diff against the same commit, or return null when it is not certain.
 *
 * It is certain when all hunks that the user saw are still there, and each other hunk only adds lines,
 * none of them equal to the draft's line: an equal one could be the draft's line.
 */
function findLine(
  { file: old, line, text }: NonNullable<LineComment["origin"]>,
  now: ChatChangedFile,
): number | null {
  const kept = (hunk: Hunk) =>
    now.hunks.find((h) => h.old_start === hunk.old_start && same(h.lines, hunk.lines));
  const own = old.hunks.find((hunk) => textAt(hunk, line) !== undefined);
  const place = own && kept(own);
  const stay = old.hunks.map(kept);
  const isCertain =
    old.old_path === now.old_path &&
    !stay.includes(undefined) &&
    now.hunks.every(
      (hunk) =>
        stay.includes(hunk) || !hunk.lines.some((row) => row[0] === "-" || row === `+${text}`),
    );
  return place && isCertain ? line + place.new_start - own.new_start : null;
}

/**
 * Put a draft comment on its line in a newer answer, or mark it when that line is not certain.
 *
 * An answer against the commit of the draft's own diff decides alone, so the mark also goes away there.
 * Another commit gives other hunks, which cannot tell where the line went. Such an answer only adds the
 * mark, unless nothing shows that the file changed.
 *
 * Args:
 *   comment: The draft. One of another card, or of the Changes pane, stays as it is.
 *   card: The card that has the answer.
 *   prefix: The folder of the card's files in the draft's path.
 *   now: The newer answer.
 *   before: The answer before it against the same commit.
 */
export function placeDraft(
  comment: LineComment,
  { card, prefix, now, before }: { card: string; prefix: string; now: Answer; before?: Answer },
): LineComment {
  const { origin, path } = comment;
  if (origin?.card !== card) return comment;
  const fileIn = (answer?: Answer) => answer?.files.find((file) => prefix + file.path === path);
  const file = fileIn(now);
  const isSameState = now.state === origin.state;
  // A change in the lines that a cut diff leaves out does not show.
  const isBlind = !isSameState && !!file?.cut;
  let line: number | null = null;
  // With no commit, the chat has no saved files, so the line is not there.
  if (!now.commit || now.commit === origin.commit) {
    if (file && !isBlind) line = findLine(origin, file);
  } else {
    const isSameFile =
      isSameState || (before?.state === origin.state && !isBlind && same(fileIn(before), file));
    const texts = file?.hunks.map((hunk) => textAt(hunk, comment.line)) ?? [];
    if (isSameFile && texts.every((text) => text === undefined || text === origin.text)) {
      return { ...comment, origin: { ...origin, state: now.state } };
    }
  }
  return line === null
    ? { ...comment, changed: true }
    : {
        ...comment,
        line,
        ...(comment.endLine && { endLine: comment.endLine + line - comment.line }),
        changed: false,
        origin: { ...origin, state: now.state },
      };
}
