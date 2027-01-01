/** Reads the engine's `git diff` text into the files that the changes pane draws. */
import type { ChatChangedFile } from "@/shared/lib/api";

/** One file's limit in the pane. Skynet's own changes answer has the same limits. */
export const MAX_SHOWN_FILES = 50;
export const MAX_FILE_LINES = 400;

const HUNK_HEADER = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/;
const C_ESCAPES: Record<string, number> = {
  a: 7,
  b: 8,
  t: 9,
  n: 10,
  v: 11,
  f: 12,
  r: 13,
  '"': 34,
  "\\": 92,
};

/** Read a path that Git quoted. Its octal escapes are UTF-8 bytes. */
function unquote(token: string): string {
  if (token.length < 2 || !token.startsWith('"') || !token.endsWith('"')) return token;
  const bytes: number[] = [];
  const encoder = new TextEncoder();
  for (const [part, octal, escape] of token.slice(1, -1).matchAll(/\\([0-7]{3})|\\(.)|[^\\]+/g)) {
    if (octal) bytes.push(parseInt(octal, 8));
    else if (escape) bytes.push(C_ESCAPES[escape] ?? escape.charCodeAt(0));
    else bytes.push(...encoder.encode(part));
  }
  return new TextDecoder().decode(new Uint8Array(bytes));
}

/** The path of a `--- a/x` or `+++ b/x` line; null for `/dev/null`. */
function markerPath(value: string): string | null {
  const path = unquote(value.split("\t", 1)[0] ?? "");
  return path === "/dev/null" ? null : path.slice(2);
}

/** Both paths of a `diff --git` line. Only a file without a text change needs it: it has the same path twice. */
function headerPath(rest: string): string {
  const quoted = /"((?:[^"\\]|\\.)*)"$/.exec(rest);
  if (quoted) return unquote(quoted[0]).slice(2);
  return rest.slice(2, 2 + (rest.length - "a/ b/".length) / 2);
}

const isPrivate = (path: string) =>
  path.split("/").some((part) => part.toLowerCase().startsWith(".env"));

/**
 * Read a patch.
 *
 * Args:
 *   patch: The output of `git diff`, with the `a/` and `b/` prefixes.
 *   truncated: The engine cut the end of the patch.
 *   maxLines: The limit of each file.
 *
 * Returns:
 *   All files of the patch. The lines of a file over the limit, a binary file or an environment file are left out.
 */
export function readPatch(
  patch: string,
  truncated = false,
  maxLines = MAX_FILE_LINES,
): ChatChangedFile[] {
  const lines = patch.split("\n");
  const files: ChatChangedFile[] = [];
  let file: ChatChangedFile | null = null;
  let kept = 0;
  let i = 0;
  while (i < lines.length) {
    const line = lines[i++] as string;
    if (line.startsWith("diff --git ")) {
      file = {
        path: headerPath(line.slice("diff --git ".length)),
        old_path: null,
        change: "edited",
        added: 0,
        removed: 0,
        note: null,
        cut: false,
        hunks: [],
      };
      kept = 0;
      files.push(file);
      continue;
    }
    if (!file) continue;
    const hunk = HUNK_HEADER.exec(line);
    if (hunk) {
      let before = Number(hunk[2] ?? 1);
      let after = Number(hunk[4] ?? 1);
      const shown: string[] = [];
      while (i < lines.length && (before > 0 || after > 0)) {
        const row = (lines[i++] as string).replace(/\r$/, "");
        if (row.startsWith("\\")) continue;
        if (row.startsWith("+")) {
          after -= 1;
          file.added = (file.added ?? 0) + 1;
        } else if (row.startsWith("-")) {
          before -= 1;
          file.removed = (file.removed ?? 0) + 1;
        } else {
          // The end of a cut patch is an empty text, not a line of the file.
          if (row === "" && i >= lines.length) break;
          before -= 1;
          after -= 1;
        }
        if (kept < maxLines) shown.push(row || " ");
        else file.cut = true;
        kept += 1;
      }
      // Some hosts cut a patch and do not say so.
      if (before > 0 || after > 0) file.cut = true;
      if (shown.length > 0)
        file.hunks.push({
          old_start: Number(hunk[1]),
          new_start: Number(hunk[3]),
          lines: shown,
        });
      continue;
    }
    if (line.startsWith("new file mode")) file.change = "added";
    else if (line.startsWith("deleted file mode")) file.change = "removed";
    else if (line.startsWith("new mode") && file.note === null) file.note = "mode";
    else if (line.startsWith("rename from ")) {
      file.change = "renamed";
      file.old_path = unquote(line.slice("rename from ".length));
    } else if (line.startsWith("rename to ")) file.path = unquote(line.slice("rename to ".length));
    else if (line.startsWith("Binary files ") || line === "GIT binary patch") {
      file.note = "binary";
      file.added = null;
      file.removed = null;
    } else if (line.startsWith("--- ")) {
      file.path = markerPath(line.slice(4)) ?? file.path;
    } else if (line.startsWith("+++ ")) {
      file.path = markerPath(line.slice(4)) ?? file.path;
    }
    if (/^(?:new file mode|deleted file mode|index \S+) 120000$/.test(line)) file.note = "link";
  }
  if (truncated && file) file.cut = true;
  for (const each of files) {
    // Only a file with no text change at all is a change of its mode.
    if (each.note === "mode" && each.hunks.length > 0) each.note = null;
    if (isPrivate(each.path) || (each.old_path && isPrivate(each.old_path))) {
      each.note = "private";
      each.hunks = [];
      each.cut = false;
    }
  }
  return files;
}
