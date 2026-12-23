import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const lineDiffUrl = new URL("../../../shared/lib/line-diff.ts", import.meta.url).href;
const diffRowsUrl = new URL("../../../shared/ui/repo-files/diff-rows.ts", import.meta.url).href;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/lib/line-diff") return { shortCircuit: true, url: lineDiffUrl };
    if (specifier === "@/shared/ui/repo-files/diff-rows") {
      return { shortCircuit: true, url: diffRowsUrl };
    }
    return nextResolve(specifier, context);
  },
});

const {
  draftRows,
  fileStats,
  fitDiffCache,
  isChanged,
  keepFiles,
  lineMap,
  replaceLine,
  turnChanges,
} = await import("./draft-changes.ts");

const lines = (n: number, from = 1) => Array.from({ length: n }, (_, i) => `line ${i + from}`);

test("a file's stats count its added and removed lines", () => {
  const files = [
    { path: "b.md", before: "x", after: "x" },
    { path: "a.py", before: "1", after: "2" },
  ];
  assert.deepEqual(fileStats(files[1]!), { added: 1, removed: 1 });
  assert.deepEqual(fileStats(files[0]!), { added: 0, removed: 0 });
});

test("a final newline is not a line: a new 3-line file counts +3", () => {
  assert.deepEqual(fileStats({ path: "a.py", before: "", after: "x\ny\nz\n" }), {
    added: 3,
    removed: 0,
  });
  assert.equal(draftRows("", "x\ny\nz\n").filter((row) => row.kind === "added").length, 3);
  const rows = draftRows("a\nb", "a\nb\n");
  assert.ok(rows.every((row) => row.kind === "same"));
  assert.deepEqual(fileStats({ path: "a.py", before: "a\nb", after: "a\nb\n" }), {
    added: 0,
    removed: 0,
  });
});

test("a change of only the final newline is not a change", () => {
  const file = { path: "metric.py", before: "x = 1", after: "x = 1\n" };
  assert.equal(isChanged(file), false);
  assert.deepEqual(fileStats(file), { added: 0, removed: 0 });
  assert.equal(isChanged({ path: "metric.py", before: "x = 1\n", after: "x = 2\n" }), true);
  assert.equal(isChanged({ path: "metric.py", before: "x", after: "x\n\n" }), true);
});

test("a file's line diff is computed once and reused while its texts stay the same", () => {
  const before = lines(50).join("\n");
  const after = before.replace("line 7", "line seven");
  const first = draftRows(before, after);
  assert.equal(draftRows(before, after), first);
  assert.notEqual(draftRows(before, `${after}\nmore`), first);
  // Many new files share the empty old text; each keeps its own diff.
  const news = Array.from({ length: 10 }, (_, i) => draftRows("", `new ${i}`));
  news.forEach((diff, i) => assert.equal(draftRows("", `new ${i}`), diff));
});

test("an unchanged file shows every line, numbered", () => {
  assert.deepEqual(
    draftRows("a\nb\n", "a\nb\n").map((r) => [r.kind, r.segments[0]?.text, r.oldLine, r.newLine]),
    [
      ["same", "a", 1, 1],
      ["same", "b", 2, 2],
    ],
  );
});

test("a line edit replaces, splits or deletes one line and keeps the final newline", () => {
  assert.equal(replaceLine("a\nb\nc\n", 2, "B"), "a\nB\nc\n");
  assert.equal(replaceLine("a\nb\nc", 2, "b1\nb2"), "a\nb1\nb2\nc");
  assert.equal(replaceLine("a\nb\nc\n", 3, null), "a\nb\n");
  assert.equal(replaceLine("a\n", 1, null), "");
  // Clearing the only line keeps an empty line, with its final newline.
  assert.equal(replaceLine("a\n", 1, ""), "\n");
  // A CRLF file keeps its line ends; the editor gives the line without its CR.
  assert.equal(replaceLine("a\r\nb\r\n", 1, "A"), "A\r\nb\r\n");
  assert.equal(replaceLine("a\r\nb\r\n", 1, "A1\nA2"), "A1\r\nA2\r\nb\r\n");
  assert.equal(replaceLine("a\r\nb\r\n", 1, null), "b\r\n");
  assert.equal(replaceLine("a\nb", 2, "B"), "a\nB");
  // With no final newline, the last line takes the file's line end, and no CR is left behind.
  assert.equal(replaceLine("a\r\nb", 2, null), "a");
  assert.equal(replaceLine("a\r\nb", 2, "b1\nb2"), "a\r\nb1\r\nb2");
  assert.equal(replaceLine("a\r\nb", 2, "B"), "a\r\nB");
});

test("the diff cache keeps every changed file of a large draft", () => {
  const files = Array.from({ length: 101 }, (_, i) => ({
    before: `cache ${i} old\n`,
    after: `cache ${i} new\n`,
  }));
  fitDiffCache(files.length);
  const first = files.map((f) => draftRows(f.before, f.after));
  const hits = files.filter((f, i) => draftRows(f.before, f.after) === first[i]).length;
  assert.equal(hits, 101);
});

test("a comment's line follows its line when lines above it move", () => {
  const text = `${lines(12).join("\n")}\n`;
  const to = lineMap(text, replaceLine(text, 3, null));
  assert.equal(to(10), 9);
  assert.equal(to(2), 2);
  // A removed line has no line in the new text.
  assert.equal(to(3), null);
  assert.equal(lineMap(text, replaceLine(text, 1, "a\nb"))(10), 11);
  assert.equal(lineMap(text, "line 1\n")(10), null);
  assert.equal(lineMap(text, "")(1), null);
});

test("a comment keeps its line in a file too large for a full diff", () => {
  const text = `${lines(2100).join("\n")}\n`;
  const edited = replaceLine(text, 5, "line 5 changed");
  assert.equal(lineMap(text, edited)(1500), 1500);
  assert.equal(lineMap(text, edited)(2000), 2000);
  assert.equal(lineMap(text, replaceLine(text, 5, "a\nb"))(1500), 1501);
  assert.equal(lineMap(text, replaceLine(text, 5, null))(1500), 1499);
  // A middle of one empty line is still a line.
  assert.equal(lineMap("a\n\nb\n", "a\nx\n\nb\n")(3), 4);
});

test("a comment on an unchanged line keeps it when far apart lines of a large file change", () => {
  const text = `${lines(2100).join("\n")}\n`;
  const to = lineMap(text, `import x\n${replaceLine(text, 2100, "last")}`);
  assert.equal(to(1000), 1001);
  assert.equal(to(2099), 2100);
  assert.equal(to(2100), null);

  // Lines that occur many times have no unique text to find them by.
  const same = Array.from({ length: 6000 }, (_, i) => (i % 3 ? "" : "}"));
  const moved = lineMap(same.join("\n"), ["import x", ...same.slice(0, -1), "last"].join("\n"));
  assert.equal(moved(3001), 3002);
  assert.equal(moved(3002), 3003);
});

test("a large file with thousands of changed lines is mapped, and fast", () => {
  const old = lines(20_000);
  // Every other line changes.
  const next = ["import x", ...old.map((l, i) => (i % 2 ? `${l} changed` : l))];
  const start = performance.now();
  const to = lineMap(old.join("\n"), next.join("\n"));
  assert.equal(to(9_999), 10_000);
  assert.equal(to(10_000), null);
  assert.equal(lineMap(old.join("\n"), lines(20_000, 50_000).join("\n"))(9_999), null);
  // Comparing all line pairs of these files takes far longer.
  assert.ok(performance.now() - start < 3000);
});

test("a changed line in each of many equal records keeps the other lines", () => {
  const records = (score: number) =>
    Array.from({ length: 2000 }, (_, i) => ["{", `"score": ${i * score},`, "},"]).flat();
  const [old, next] = [records(1), records(-3)];
  const to = lineMap(old.join("\n"), next.join("\n"));
  for (const line of [4, 3001, 3003, 5998]) assert.equal(to(line), line);
  assert.equal(to(3002), null);
});

test("a comment stays with its record when an equal-looking record goes in above it", () => {
  const record = (name: string) => ["{", name, "}"];
  const old = ["top", ...record("a"), ...record("b"), "end"].join("\n");
  const next = ["new top", ...record("a"), ...record("x"), ...record("b"), "new end"].join("\n");
  const to = lineMap(old, next);
  assert.deepEqual([5, 6, 7].map(to), [8, 9, 10]);
});

/** The slow reference: whether some smallest diff keeps a line, from the table of all line pairs. */
function keptLines(a: readonly string[], b: readonly string[]): (i: number, j: number) => boolean {
  const table = (x: readonly string[], y: readonly string[]) => {
    const w = y.length + 1;
    const t = new Uint16Array((x.length + 1) * w);
    for (let i = 1; i <= x.length; i++)
      for (let j = 1; j <= y.length; j++)
        t[i * w + j] =
          x[i - 1] === y[j - 1]
            ? t[(i - 1) * w + j - 1]! + 1
            : Math.max(t[(i - 1) * w + j]!, t[i * w + j - 1]!);
    return (i: number, j: number) => t[i * w + j]!;
  };
  const start = table(a, b);
  const end = table(a.toReversed(), b.toReversed());
  const all = start(a.length, b.length);
  return (i, j) =>
    a[i] === b[j] && start(i, j) + 1 + end(a.length - 1 - i, b.length - 1 - j) === all;
}

test("a line is gone only when no smallest diff keeps it, in any file and for any edits", () => {
  let seed = 7;
  const random = (n: number) => (seed = (seed * 48271) % 2147483647) % n;
  const check = (a: readonly string[], b: readonly string[], asked: readonly number[]) => {
    const to = lineMap(a.join("\n"), b.join("\n"));
    const kept = keptLines(a, b);
    for (const i of asked) {
      const line = to(i + 1);
      if (line === null) assert.ok(!b.some((_, j) => kept(i, j)), `line ${i + 1} is not gone`);
      else assert.ok(kept(i, line - 1), `line ${i + 1} does not go to ${line}`);
    }
  };
  // Line counts around the 32 lines of one step, too.
  for (let round = 0; round < 400; round++) {
    const text = () => Array.from({ length: 1 + random(70) }, () => "abcd"[random(1 + random(4))]!);
    const a = text();
    check(a, text(), [...a.keys()]);
  }
  // Large files of mostly repeated lines; [edits, how many lines lie between them].
  for (const [edits, gap] of [
    [2, 2000],
    [40, 50],
    [1500, 1],
    [2400, 0],
  ] as const) {
    const line = () => (random(4) ? ["", "}", "{", "  return"][random(4)]! : `x = ${random(900)}`);
    const a = Array.from({ length: 2500 }, line);
    const b: string[] = [];
    let left = edits;
    let next = 1;
    a.forEach((old, i) => {
      if (left === 0 || i < next) return b.push(old);
      left--;
      next = i + 1 + random(2 * gap + 1);
      const kind = random(3);
      if (kind === 0) b.push(line(), old);
      else if (kind === 1) b.push(`changed ${i}`);
      return b.length;
    });
    check(
      a,
      b,
      Array.from({ length: 25 }, () => random(a.length)),
    );
  }
});

test("keepFiles keeps the object of each file whose texts did not change", () => {
  const a = { path: "a", before: "1", after: "2" };
  const b = { path: "b", before: "x", after: "y" };
  const prev = [a, b];
  assert.equal(keepFiles(prev, [{ ...a }, { ...b }]), prev);
  const next = keepFiles(prev, [{ ...a }, { ...b, after: "z" }]);
  assert.notEqual(next, prev);
  assert.equal(next[0], a);
  assert.deepEqual(next[1], { ...b, after: "z" });
  assert.deepEqual(keepFiles(prev, [{ ...b }]), [b]);
});

test("a turn's changes hold each changed file's texts before and after the turn", () => {
  const start = { "a.py": "x = 1\n", "b.py": "same\n", "c.py": "y\n" };
  const end = { "a.py": "x = 2\n", "b.py": "same", "new.py": "z\n" };
  // b.py only lost its final newline; c.py left the draft: neither shows.
  assert.deepEqual(
    [...turnChanges(start, end)],
    [
      ["a.py", { before: "x = 1\n", after: "x = 2\n" }],
      ["new.py", { before: null, after: "z\n" }],
    ],
  );
});

test("a turn that wrote nothing has no changes", () => {
  const texts = { "a.py": "x\n" };
  assert.equal(turnChanges(texts, texts).size, 0);
  assert.equal(turnChanges({}, {}).size, 0);
});
