/*
 * The links in a terminal: web addresses and project files, opened with Cmd+click
 * (Ctrl+click outside a Mac). Nothing here opens without that click.
 * The patterns come from T3 Code (MIT), packages/terminal-ghostty/src/links.ts.
 */

import type { IBufferRange, ILink, ILinkHandler, Terminal } from "@xterm/xterm";
// @ts-expect-error TS5097 -- extensionful so node --test resolves the import
import { isMac } from "../hooks/use-is-mac.ts";

export interface TerminalLink {
  kind: "url" | "path";
  /** The web address, or the path without its line number. */
  target: string;
  /** Where the link is in the line. */
  start: number;
  end: number;
}

// Persian and other scripts join letters with zero-width characters.
const WORD = String.raw`\p{L}\p{M}\p{N}_\u200C\u200D`;
const URL_PATTERN = new RegExp(
  String.raw`https?://(?:[${WORD}\-.~:/?#@!$&*+,;=%]|\([^\s()]*\)|\[[^\s[\]]*\])+(?<![.,:;!?*])`,
  "giu",
);
const FILE_URL_PATTERN = /file:\/\/[^\s"'`<>()]+(?<![.,:;!?*])/giu;

const FIRST_CHAR = String.raw`[${WORD}.~@$+\-]`;
const TOKEN_START = String.raw`(?<![${WORD}.~@$+\-/\\])`;
// Route folders such as `[id]` and `(home)` are part of a path; `a.ts[4]` and `a.ts(3,7)` are not.
const ROUTE_PART = String.raw`(?:\[{1,2}[${WORD}.\-]+\]{1,2}(?=[${WORD}./\\\-])|\([${WORD}.\-]+\)(?=[/\\]))`;
// Next.js puts `(.)`, `(..)` or `(...)` in front of the folder name of an intercepting route.
const INTERCEPT = String.raw`(?:(?:\(\.{1,3}\)){1,9}(?=[${WORD}\-([]))?`;
const PATH_CHAR = String.raw`(?:[${WORD}.~@$+\-#=%]|${ROUTE_PART})`;
const LINE_AND_COLUMN = String.raw`(?::\d+){0,2}`;
// `dir/file`, `/dir`, `~/dir` or `C:\dir`, or a lone `file.ext` that a position follows.
const PATH_PATTERN = new RegExp(
  String.raw`${TOKEN_START}${INTERCEPT}${ROUTE_PART}?(?:(?:[A-Za-z]:|${FIRST_CHAR}+)?(?:[/\\]${INTERCEPT}${PATH_CHAR}+)+(?:(?<!\.)|(?<=[/\\]\.{1,2}))|${FIRST_CHAR}*\.\p{L}[${WORD}]*(?=:\d|\(\d+[,:)]|[,:]?(?: on)? line \d))${LINE_AND_COLUMN}`,
  "gu",
);
const QUOTED_PATTERN = new RegExp(
  String.raw`(?<![${WORD}])(["'\x60])((?:(?!\1).)*?(?:[/\\](?:(?!\1).)*|\.\p{L}[${WORD}]*${LINE_AND_COLUMN}))\1(?![${WORD}])`,
  "gu",
);
const POSITION = /(?::\d+){1,2}$/;
// Only a file opens, so a path must end in a file name with a type.
const FILE_NAME = /\.\p{L}[\p{L}\p{N}_-]*$/u;

/** The path in a `file://` address of this computer, or null. */
function filePath(url: string): string | null {
  try {
    const { pathname } = new URL(url);
    return decodeURIComponent(pathname);
  } catch {
    return null;
  }
}

/** The links on a line. They do not overlap: the first one found keeps its place. */
export function terminalLinks(line: string): TerminalLink[] {
  const links: TerminalLink[] = [];
  const add = (kind: TerminalLink["kind"], target: string, start: number, end: number) => {
    if (links.some((link) => start < link.end && link.start < end)) return;
    links.push({ kind, target, start, end });
  };
  const addPath = (text: string, start: number) => {
    const target = text.replace(POSITION, "");
    if (FILE_NAME.test(target)) add("path", target, start, start + text.length);
  };
  for (const { 0: url, index } of line.matchAll(URL_PATTERN))
    add("url", url, index, index + url.length);
  for (const { 0: url, index } of line.matchAll(FILE_URL_PATTERN)) {
    const path = filePath(url.replace(POSITION, ""));
    if (path) add("path", path, index, index + url.length);
  }
  // `PATH_PATTERN` already finds a quoted `dir/file` without these characters.
  for (const { 2: path = "", index } of line.matchAll(QUOTED_PATTERN))
    if (/[ ,']/u.test(path) || !/[/\\]/u.test(path)) addPath(path, index + 1);
  for (const { 0: path, index } of line.matchAll(PATH_PATTERN)) addPath(path, index);
  return links;
}

/** How many rows of a wrapped line to read on each side, so one huge line cannot stop the app. */
const WRAP_ROWS = 20;

/** A line's text over its wrapped rows, and the cell of each character. */
function wrappedLine(term: Pick<Terminal, "buffer">, row: number) {
  const buffer = term.buffer.active;
  let first = row;
  while (row - first < WRAP_ROWS && buffer.getLine(first - 1)?.isWrapped) first -= 1;
  let text = "";
  const cells: Array<{ x: number; y: number; width: number }> = [];
  for (let y = first; y <= row + WRAP_ROWS; y++) {
    const line = buffer.getLine(y - 1);
    if (!line || (y > first && !line.isWrapped)) break;
    for (let x = 0; x < line.length; x++) {
      const cell = line.getCell(x);
      const width = cell?.getWidth() ?? 1;
      // The second half of a wide character holds no text.
      if (width === 0) continue;
      const chars = cell?.getChars() || " ";
      text += chars;
      for (let i = 0; i < chars.length; i++) cells.push({ x: x + 1, y, width });
    }
  }
  return { text, cells };
}

/** Cmd+click on a Mac, Ctrl+click elsewhere. */
const opens = (event: MouseEvent) =>
  isMac() ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey;

/** Open a web address outside the app. Any other kind of address does nothing. */
function openWeb(event: MouseEvent, url: string) {
  if (opens(event) && /^https?:\/\//i.test(url)) window.open(url, "_blank", "noopener,noreferrer");
}

/** For the addresses that a program marks itself (OSC 8): xterm.js would open them on a plain click. */
export const webLinkHandler: ILinkHandler = { activate: openWeb };

/**
 * Make the web addresses and the files in a terminal clickable.
 *
 * Args:
 *   term: The terminal.
 *   fileOpener: Gives the call that opens a file, or null when files cannot open here.
 */
export function linkTerminal(
  term: Pick<Terminal, "buffer" | "registerLinkProvider">,
  fileOpener: () => ((path: string) => void) | null,
) {
  term.registerLinkProvider({
    provideLinks(row, callback) {
      const { text, cells } = wrappedLine(term, row);
      const links = terminalLinks(text).flatMap(({ kind, target, start, end }): ILink[] => {
        if (kind === "path" && !fileOpener()) return [];
        const from = cells[start]!;
        const to = cells[end - 1]!;
        const range: IBufferRange = {
          start: { x: from.x, y: from.y },
          end: { x: to.x + to.width - 1, y: to.y },
        };
        const activate = (event: MouseEvent) => {
          if (kind === "url") openWeb(event, target);
          else if (opens(event)) fileOpener()?.(target);
        };
        return [{ range, text: target, activate }];
      });
      callback(links.length ? links : undefined);
    },
  });
}
