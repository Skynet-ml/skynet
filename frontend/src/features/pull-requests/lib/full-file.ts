import type { DiffLine } from "@/features/submit/diff";

const linesOf = (content: string) => {
  const lines = content.split(/\r?\n/);
  if (lines.at(-1) === "") lines.pop();
  return lines;
};
const alike = (a: string | undefined, b: string | undefined) =>
  a !== undefined && b !== undefined && a.replace(/\s+/g, "") === b.replace(/\s+/g, "");

/**
 * The change with all lines of its file, so the unchanged ones can open.
 *
 * Returns null when the two texts do not give exactly these hunks: the file changed after the diff was read.
 */
export function fullFile(
  hunks: DiffLine[][],
  { before, after }: { before: string; after: string },
): DiffLine[] | null {
  const old = linesOf(before);
  const next = linesOf(after);
  const all: DiffLine[] = [];
  // The number of lines that are already in `all`, for each text.
  let oldAt = 0;
  let newAt = 0;
  const same = (count: number) => {
    for (let n = 0; n < count; n += 1) {
      const text = next[newAt];
      if (text === undefined || !alike(old[oldAt], text)) return false;
      all.push({ kind: "same", text, oldNo: ++oldAt, newNo: ++newAt });
    }
    return true;
  };
  for (const hunk of hunks) {
    const first = hunk[0];
    if (!first) continue;
    const gap = first.kind === "add" ? (first.newNo ?? 0) - 1 - newAt : (first.oldNo ?? 0) - 1 - oldAt;
    if (gap < 0 || !same(gap)) return null;
    for (const line of hunk) {
      if (line.kind !== "add" && (line.oldNo !== oldAt + 1 || !alike(old[oldAt++], line.text)))
        return null;
      if (line.kind !== "del" && (line.newNo !== newAt + 1 || !alike(next[newAt++], line.text)))
        return null;
      all.push(line);
    }
  }
  const rest = next.length - newAt;
  return rest === old.length - oldAt && same(rest) ? all : null;
}
