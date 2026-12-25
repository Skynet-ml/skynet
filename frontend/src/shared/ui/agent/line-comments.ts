/**
 * Comments the user left on lines of the Changes pane's diffs. They ride
 * inside the next message string as tagged blocks after the typed text, so
 * the agent reads the file, the line and the comment, and the sent bubble
 * shows each one as a row linked to its line.
 */

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { changed } from "./model-parts.ts";
import type { MidTurnQueue } from "./steer-queue";

// A stable id per comment object. An edit or a line move replaces the object,
// so those carry the old object's id to the new one.
const commentIds = new WeakMap<LineComment, string>();
let lastCommentId = 0;

/** Give a comment its stable id, made on first use. */
export function lineCommentId(comment: LineComment): string {
  let id = commentIds.get(comment);
  if (!id) {
    id = `c${++lastCommentId}`;
    commentIds.set(comment, id);
  }
  return id;
}

/** Give the comment that replaces another the other's id, and return it. */
export function carryLineCommentId(from: LineComment, to: LineComment): LineComment {
  commentIds.set(to, lineCommentId(from));
  return to;
}

/** A comment on one line of a file's current text. */
export interface LineComment {
  path: string;
  line: number;
  text: string;
  /** The file's text when the user commented; the queued `line` is a line of it. */
  on?: string;
  /** The commented line is not in the file now, or the file is not loaded: do not send it. */
  lost?: boolean;
  /** The commented line's text, as `quoteLine` cuts it. */
  quote?: string;
  /** The file changed, and the comment's line is not certain now. */
  changed?: boolean;
  /** The mark comes from a diff that does not show the line's text, so a better diff can take it back. */
  unsure?: boolean;
}

const BLOCK_RE =
  /\n*<line_comment path="([^"]*)" line="(\d+)">\n?(?:<line_text>(.*)<\/line_text>\n)?([\s\S]*?)\n?<\/line_comment>/g;

const MAX_QUOTE_CHARS = 200;
// A copy of the text further away than this is probably another line.
const NEAR_LINES = 200;

/** Cut a file's line to the short, one-line text that goes with its comment. */
export function quoteLine(text: string): string {
  return [...text.slice(0, 2 * MAX_QUOTE_CHARS).replace(/[\p{Cc}\u2028\u2029]/gu, " ")]
    .slice(0, MAX_QUOTE_CHARS)
    .join("");
}

/**
 * Put a draft comment on the line that it is about, after the file changed.
 *
 * Args:
 *   comment: The draft, with the text of its line.
 *   lines: The lines of the new file that the view shows.
 *   before: The lines of the old file that the view showed.
 *
 * Returns:
 *   The draft on the one near line with the same text, or the draft marked as changed.
 */
export function placeLineComment(
  comment: LineComment,
  lines: ReadonlyArray<{ no: number; text: string }>,
  before: ReadonlyArray<{ no: number; text: string }> = [],
): LineComment {
  const isSame = ({ no, text }: { no: number; text: string }) =>
    Math.abs(no - comment.line) <= NEAR_LINES && quoteLine(text) === comment.quote;
  const same = comment.quote?.trim() ? lines.filter(isSame) : [];
  const only = same.length === 1 ? same[0]!.no : null;
  // An equal line that was there before can be the one that stays, so the draft must not go to it.
  const changed =
    only === null ||
    (only !== comment.line && before.some((old) => old.no !== comment.line && isSame(old)));
  const line = changed ? comment.line : only;
  return line === comment.line && changed === !!comment.changed
    ? comment
    : { ...comment, line, changed };
}

/**
 * Add line comments to a message, after everything else in it.
 *
 * Args:
 *   message: The message string, with any pasted-text and file blocks.
 *   comments: The comments to send with it.
 *
 * Returns:
 *   The message with one block per comment; the message itself when there are none.
 */
export function joinLineComments(message: string, comments: readonly LineComment[]): string {
  if (!comments.length) return message;
  const blocks = comments
    .map((c) => {
      const path = c.path.replace(/["<>\r\n]/g, "_");
      const text = c.text.replaceAll("</line_comment>", "</line_comment >");
      // Other people can write the quoted line, so it must not hold a tag of these blocks.
      const quote =
        c.quote === undefined
          ? ""
          : `<line_text>${quoteLine(c.quote).replace(/<(?=\/?line_)/g, "< ")}</line_text>\n`;
      return `<line_comment path="${path}" line="${Math.max(1, Math.floor(c.line))}">\n${quote}${text}\n</line_comment>`;
    })
    .join("\n\n");
  return message ? `${message}\n\n${blocks}` : blocks;
}

/**
 * Take the line comments out of a message.
 *
 * Args:
 *   message: A message string.
 *
 * Returns:
 *   The message without its comment blocks, and the comments in order.
 */
export function splitLineComments(message: string): { rest: string; comments: LineComment[] } {
  const comments: LineComment[] = [];
  const rest = message.replace(
    BLOCK_RE,
    (_, path: string, line: string, quote: string | undefined, text: string) => {
      comments.push({ path, line: Number(line), text, ...(quote !== undefined && { quote }) });
      return "";
    },
  );
  return { rest: comments.length ? rest.replace(/^\n+/, "") : rest, comments };
}

/**
 * Send line comments with a message the user steers or queues mid-turn.
 *
 * Args:
 *   midTurn: The agent's mid-turn queue.
 *   comments: The comments to send with the next message.
 *   clear: Drops the comments once they are sent.
 *
 * Returns:
 *   The queue, unchanged when there are no comments.
 */
export function withLineComments(
  midTurn: MidTurnQueue,
  comments: readonly LineComment[],
  clear?: () => void,
): MidTurnQueue {
  if (!comments.length) return midTurn;
  return {
    ...midTurn,
    steer: (message) => {
      midTurn.steer(changed(message, (text) => joinLineComments(text.trim(), comments)));
      clear?.();
    },
    queue: (message) => {
      midTurn.queue(changed(message, (text) => joinLineComments(text.trim(), comments)));
      clear?.();
    },
  };
}
