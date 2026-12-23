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

const records = (names: readonly string[]) => names.map((n) => ["  {", `    "id": "${n}"`, "  },"]);
const functions = (names: readonly string[]) =>
  names.map((n) => ["@pytest.fixture", `def ${n}():`, "    return 1", ""]);
const names = ["a", "b", "c", "d", "e"];
for (const [kind, blocks, added] of [
  ["unique lines", names.map((n) => [n]), ["x"]],
  ["records with repeated lines", records(names), records(["x"])[0]!],
  ["functions with empty lines", functions(names), functions(["x"])[0]!],
  ["records with no indent", names.map((n) => ["{", n, "}"]), ["{", "x", "}"]],
] as const) {
  // One edit alone, and the same edit in a file whose first and last lines change too.
  for (const [ends, first, last] of [
    ["one edit", ["top"], ["bottom"]],
    ["one edit in a file with no other lines", [], []],
    ["three edits", ["new top", "more"], ["new bottom"]],
  ] as const) {
    test(`${kind}, ${ends}: each line follows an insert, a delete and a replace`, () => {
      const [top, bottom] = first.length ? [["top"], ["bottom"]] : [[], []];
      const old = [...top, ...blocks.flat(), ...bottom];
      const numbers = old.map((_, i) => i + 1);
      const same = ends === "three edits" ? -1 : 1;
      const check = (now: ReadonlyArray<readonly [readonly string[], boolean]>, what: string) => {
        const text = [...first, ...now.flatMap(([lines]) => lines), ...last, ""].join("\n");
        const expected = top.map((): number | null => (same > 0 ? 1 : null));
        let line = first.length;
        for (const [lines, kept] of now) {
          if (kept) expected.push(...lines.map((_, i) => line + i + 1));
          else if (what.startsWith("delete")) expected.push(...blocks[0]!.map(() => null));
          line += lines.length;
        }
        expected.push(...bottom.map(() => (same > 0 ? line + 1 : null)));
        assert.deepEqual(numbers.map(lineMap([...old, ""].join("\n"), text)), expected, what);
      };
      const kept = blocks.map((lines) => [lines, true] as const);
      for (const at of [0, 2, 4, 5]) {
        check([...kept.slice(0, at), [added, false], ...kept.slice(at)], `insert at ${at}`);
      }
      for (const at of [0, 2, 4]) {
        check([...kept.slice(0, at), [[], false], ...kept.slice(at + 1)], `delete at ${at}`);
        // One line of the block gets another text.
        const start = top.length + at * blocks[0]!.length;
        const line = start + Math.min(1, blocks[0]!.length - 1);
        const next = [...first, ...blocks.flat(), ...last];
        const shift = first.length - top.length;
        next[line + shift] = "    changed";
        const to = lineMap([...old, ""].join("\n"), [...next, ""].join("\n"));
        assert.deepEqual(
          numbers.slice(top.length, old.length - bottom.length).map(to),
          numbers
            .slice(top.length, old.length - bottom.length)
            .map((n) => (n === line + 1 ? null : n + shift)),
          `replace at ${at}`,
        );
      }
    });
  }
}

test("many small edits, one after another, give the lines that one edit gives", () => {
  const old = ["[", ...records(names).flat(), "]"].join("\n");
  const block = `${records(["x"])[0]!.join("\n")}\n`;
  const at = old.indexOf("  {", 20);
  const insert = (n: number) => old.slice(0, at) + block.slice(0, n) + old.slice(at);
  // Each key press reads the map again; the last one is the whole record.
  const maps = Array.from({ length: block.length }, (_, n) => lineMap(old, insert(n + 1)));
  assert.deepEqual([4, 5, 6, 7].map(maps.at(-1)!), [4, 8, 9, 10]);
  assert.deepEqual([4, 5, 6, 7].map(lineMap(old, insert(block.length))), [4, 8, 9, 10]);
});

test("the comments on one text share one line map", () => {
  const old = lines(50).join("\n");
  const now = `new\n${old}`;
  const map = lineMap(old, now);
  // An edit of another file with comments does not drop it.
  lineMap("other", "other file");
  assert.equal(lineMap(old, now), map);
  assert.notEqual(lineMap(old, `${now}\nmore`), map);
});

/** Records, and the same records with one line of each indented again, between a head and an end. */
function reformat(count: number): (line: number) => number | null {
  const text = (indent: string) =>
    Array.from({ length: count }, (_, i) => [
      "  {",
      `    "id": ${i},`,
      `${indent}"n": ${i}`,
      "  },",
    ]);
  const file = (records: string[][]) => ["[", "", ...records.flat(), "", "]"].join("\n");
  return lineMap(file(text("    ")), file(text("      ")));
}
/** The new line of each of a record's four lines, from the record's number. */
const recordLines = (to: (line: number) => number | null, record: number) =>
  [3, 4, 5, 6].map((line) => to(record * 4 + line));

test("a reformat of every record keeps the other lines up to the limit, and the sure ones above it", () => {
  // The sizes just below and just above the step limit; a new limit needs new sizes.
  const [below, above] = [4823, 4824];
  const record = 2000;
  const line = record * 4 + 3;
  assert.deepEqual(recordLines(reformat(below), record), [line, line + 1, null, line + 3]);
  // A repeated line has no sure match now; a line that occurs once has.
  assert.deepEqual(recordLines(reformat(above), record), [null, line + 1, null, null]);
});

test("above the limit, a comment outside the changed part stays on its line", () => {
  const count = 25_000;
  const to = reformat(count);
  assert.deepEqual([1, 2, 3, 4].map(to), [1, 2, 3, 4]);
  const end = count * 4 + 4;
  assert.deepEqual([end - 2, end - 1, end].map(to), [end - 2, end - 1, end]);
  assert.deepEqual(recordLines(to, 12_000), [null, 48_004, null, null]);
});

test("above the limit, unrelated texts keep only lines that occur once, in order", () => {
  let seed = 11;
  const random = (n: number) => (seed = (seed * 48271) % 2147483647) % n;
  const repeated = () => Array.from({ length: 50_000 }, () => `line ${random(8)}`);
  const [a, b] = [repeated(), repeated()];
  a[0] = "old top";
  b[0] = "new top";
  a[49_999] = "old end";
  b[49_999] = "new end";
  // "moved" goes above the other two, so it is not in order with them.
  [a[10_000], a[20_000], a[30_000]] = ["one", "two", "moved"];
  [b[15_000], b[40_000], b[5000]] = ["one", "two", "moved"];
  const to = lineMap(a.join("\n"), b.join("\n"));
  const kept = a.flatMap((_, i) => (to(i + 1) === null ? [] : [[i + 1, to(i + 1)]]));
  assert.deepEqual(kept, [
    [10_001, 15_001],
    [20_001, 40_001],
  ]);
});

/** The slow reference: the most lines a diff can keep, from the table of all line pairs. */
function mostKept(a: readonly string[], b: readonly string[]): number {
  let row = new Uint16Array(b.length + 1);
  for (const line of a) {
    const next = new Uint16Array(b.length + 1);
    for (let j = 1; j <= b.length; j++)
      next[j] = line === b[j - 1] ? row[j - 1]! + 1 : Math.max(row[j]!, next[j - 1]!);
    row = next;
  }
  return row[b.length]!;
}

test("a line map keeps as many lines as a smallest diff, in any file and for any edits", () => {
  let seed = 7;
  const random = (n: number) => (seed = (seed * 48271) % 2147483647) % n;
  const check = (a: readonly string[], b: readonly string[]) => {
    const to = lineMap(a.join("\n"), b.join("\n"));
    let last = 0;
    let kept = 0;
    a.forEach((text, i) => {
      const line = to(i + 1);
      if (line === null) return;
      assert.equal(b[line - 1], text);
      assert.ok(line > last, "two lines never swap or share a line");
      last = line;
      kept++;
    });
    assert.equal(kept, mostKept(a, b));
  };
  // Line counts around the 32 lines of one step, too.
  for (let round = 0; round < 600; round++) {
    const text = () => Array.from({ length: 1 + random(90) }, () => "abcd"[random(1 + random(4))]!);
    check(text(), text());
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
    check(a, b);
    // A moved half is farther away than the lines the first look covers.
    check(a, [...b.slice(1250), ...b.slice(0, 1250)]);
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
