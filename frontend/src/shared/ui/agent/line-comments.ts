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
}

const BLOCK_RE = /\n*<line_comment path="([^"]*)" line="(\d+)">\n?([\s\S]*?)\n?<\/line_comment>/g;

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
      return `<line_comment path="${path}" line="${Math.max(1, Math.floor(c.line))}">\n${text}\n</line_comment>`;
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
  const rest = message.replace(BLOCK_RE, (_, path: string, line: string, text: string) => {
    comments.push({ path, line: Number(line), text });
    return "";
  });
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
