import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  BLUE_ORANGE_DIFF,
  DARK_THEMES,
  LIGHT_THEMES,
  THEME_DIFF_TINTS,
  codePalette,
  diffColorRules,
  diffColors,
} from "./code-appearance.ts";

void test("an unknown theme id gets the default diff pair", () => {
  assert.deepEqual(diffColors("light", "nope"), ["#00a240", "#ba2623"]);
  assert.deepEqual(diffColors("dark", "nope"), ["#40c977", "#fa423e"]);
});

void test("an id that names an Object.prototype member gets the default diff pair", () => {
  assert.deepEqual(diffColors("light", "constructor"), diffColors("light", "skynet"));
  assert.deepEqual(diffColors("dark", "toString"), diffColors("dark", "skynet"));
  assert.deepEqual(diffColors("dark", "__proto__"), diffColors("dark", "skynet"));
});

void test("every code theme has its own diff pair", () => {
  for (const [mode, themes] of [
    ["light", LIGHT_THEMES],
    ["dark", DARK_THEMES],
  ] as const) {
    const fallback = diffColors(mode, "skynet");
    for (const { id } of themes) {
      if (id === "skynet") continue;
      assert.notDeepEqual(diffColors(mode, id), fallback, `${mode} theme ${id} has no diff pair`);
    }
  }
});

// Read the tokens from globals.css, so a change to a mix percentage is checked too.
const css = readFileSync(new URL("../../app/globals.css", import.meta.url), "utf8");
const block = (selector: string) => {
  const start = css.indexOf(`\n${selector} {`);
  return css.slice(start, css.indexOf("\n}", start));
};
const token = (body: string, name: string) => {
  const m = new RegExp(`\\n\\s*--${name}:\\s*([^;]+);`).exec(body);
  assert.ok(m, `--${name} is missing`);
  return m[1]!.trim();
};
const mixPercent = (value: string) => {
  const m = /^color-mix\(in srgb, var\(--diff-(?:added|removed)\) (\d+)%, (.+)\)$/.exec(value);
  assert.ok(m, `unexpected mix: ${value}`);
  return Number(m[1]) / 100;
};
// A theme's line and word tint shares: globals.css holds the Skynet ones, and
// DiffColorStyle writes THEME_DIFF_TINTS for every other theme.
const tintShares = (
  body: string,
  mode: "light" | "dark",
  id: string,
  kind: "added" | "removed",
) => {
  if (id !== "skynet") {
    const { bg, emphasis } = THEME_DIFF_TINTS[mode][kind];
    return { tint: bg / 100, word: emphasis / 100 };
  }
  return {
    tint: mixPercent(token(body, `diff-${kind}-bg`)),
    word: mixPercent(token(body, `diff-${kind}-emphasis`)),
  };
};

type Rgb = [number, number, number];
const rgb = (hex: string): Rgb => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)) as Rgb;
const mix = (a: Rgb, b: Rgb, p: number): Rgb => a.map((v, i) => v * p + b[i]! * (1 - p)) as Rgb;
const luminance = (c: Rgb) => {
  const [r, g, b] = c.map((v) => {
    const s = v / 255;
    return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!;
};
const contrast = (a: Rgb, b: Rgb) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi! + 0.05) / (lo! + 0.05);
};

// The user can replace the pair of every theme by blue and orange.
const pairs = (mode: "light" | "dark", id: string) =>
  [
    [id, diffColors(mode, id)],
    ["blue-orange", BLUE_ORANGE_DIFF[mode]],
  ] as const;

const source = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

const MODES = [
  ["light", ":root", LIGHT_THEMES, 0.05],
  ["dark", ".dark", DARK_THEMES, 0.3],
] as const;

// Each theme's diff surfaces: the page (repo files, best version) and the
// theme's code background (the review pane and the editor paint it).
function* surfaces() {
  for (const [mode, selector, themes, gutterShade] of MODES) {
    const body = block(selector);
    const page = rgb(token(body, "background"));
    const foreground = rgb(token(body, "foreground"));
    for (const [i, kind] of (["added", "removed"] as const).entries()) {
      const textShare = mixPercent(token(body, `diff-${kind}-text`));
      assert.match(token(body, `diff-${kind}-text`), /var\(--foreground\)\)$/);
      for (const { id } of themes) {
        for (const [pair, where, ground] of pairs(mode, id).flatMap(
          (pair) =>
            [
              [pair, "page", page],
              [pair, "code", rgb(codePalette(mode, id).bg)],
            ] as const,
        )) {
          const base = rgb(pair[1][i]!);
          const shares = tintShares(body, mode, pair[0], kind);
          const line = mix(base, ground, shares.tint);
          yield {
            name: `${mode} ${id} with ${pair[0]} ${kind} on the ${where}`,
            mode,
            id,
            kind,
            where,
            foreground,
            text: mix(base, foreground, textShare),
            ground,
            line,
            // The review gutter adds a black inset shade over the line tint.
            gutter: mix([0, 0, 0], line, gutterShade),
            // A changed word's tint stacks on its line tint.
            word: mix(base, line, shares.word),
          };
        }
      }
    }
  }
}

const atLeastAA = (ratio: number, what: string) =>
  assert.ok(ratio >= 4.5, `${what}: ${ratio.toFixed(2)}:1`);

void test("diff text reaches 4.5:1 on the page and on every code theme's background", () => {
  for (const s of surfaces()) {
    atLeastAA(contrast(s.text, s.ground), `${s.name}, plain`);
    atLeastAA(contrast(s.text, s.line), `${s.name}, tinted line`);
    atLeastAA(contrast(s.text, s.gutter), `${s.name}, gutter`);
  }
});

void test("page text reaches 4.5:1 on a changed word", () => {
  for (const s of surfaces()) {
    // Other code themes color their code with the theme's own syntax colors.
    if (s.where === "code" && s.id !== "skynet") continue;
    atLeastAA(contrast(s.foreground, s.word), s.name);
  }
});

// Before the per-theme pairs, the review pane tinted a line with --success-dim
// or --danger-dim and a changed word with --success or --danger at 20% on top.
const OLD_WORD_SHARE = 0.2;
const dimShare = (value: string) => {
  const m = /^rgba\(\d+, \d+, \d+, ([\d.]+)\)$/.exec(value);
  assert.ok(m, `unexpected dim tint: ${value}`);
  return Number(m[1]);
};

void test("syntax colors keep their old contrast, or 4.5:1, on a changed line and word", () => {
  for (const [mode, selector, themes] of MODES) {
    const body = block(selector);
    for (const { id } of themes) {
      const { bg, ...palette } = codePalette(mode, id);
      let colors: Record<string, string> = palette;
      let ground = rgb(bg);
      if (id === "skynet") {
        // The Skynet review pane paints the globals.css --code-* tokens on --ide-code-bg.
        colors = Object.fromEntries(
          [...body.matchAll(/\n\s*--(code-[a-z]+):\s*(#[0-9a-f]{6});/g)].map((m) => [m[1]!, m[2]!]),
        );
        assert.ok(Object.keys(colors).length >= 9, `${selector} has too few --code-* tokens`);
        const ideBg = [
          ...css.matchAll(new RegExp(`\n\\${selector} \\{\\n\\s*--ide-code-bg:\\s*([^;]+);`, "g")),
        ];
        assert.equal(ideBg.length, 1, `${selector} --ide-code-bg`);
        const value = ideBg[0]![1]!.trim();
        // A transparent code ground shows the page under it.
        ground = rgb(value === "transparent" ? token(body, "background") : value);
      }
      for (const [pair, i, kind, old] of pairs(mode, id).flatMap(
        (pair) =>
          [
            [pair, 0, "added", "success"],
            [pair, 1, "removed", "danger"],
          ] as const,
      )) {
        const oldBase = rgb(token(body, old));
        const oldLine = mix(oldBase, ground, dimShare(token(body, `${old}-dim`)));
        const oldWord = mix(oldBase, oldLine, OLD_WORD_SHARE);
        const base = rgb(pair[1][i]!);
        const shares = tintShares(body, mode, pair[0], kind);
        const line = mix(base, ground, shares.tint);
        const word = mix(base, line, shares.word);
        for (const [name, hex] of Object.entries(colors)) {
          const c = rgb(hex);
          for (const [where, now, before] of [
            ["line", line, oldLine],
            ["word", word, oldWord],
          ] as const) {
            const [n, o] = [contrast(c, now), contrast(c, before)];
            assert.ok(
              n >= Math.min(o, 4.5),
              `${mode} ${id} with ${pair[0]} ${kind} ${name} on a ${where}: ${n.toFixed(2)} < ${o.toFixed(2)}`,
            );
          }
        }
      }
    }
  }
});

// Before the per-theme pairs, the page diffs (repo files, best version) used
// these fixed tints, with the changed-word tint on top of the line tint.
const OLD_PAGE_TINTS = {
  added: { line: [[138, 154, 91], 0.28], word: [[138, 154, 91], 0.55] },
  removed: { line: [[168, 90, 59], 0.22], word: [[168, 90, 59], 0.45] },
} as const;

void test("page code colors keep their old contrast, or 4.5:1, on a changed line and word", () => {
  for (const [mode, selector, themes] of MODES) {
    const body = block(selector);
    const page = rgb(token(body, "background"));
    // The page diffs sit on bg-muted/30, over a card or over the page.
    const muted = rgb(token(body, "muted"));
    const grounds = [
      ["page", page],
      ["muted on the page", mix(muted, page, 0.3)],
      ["muted on a card", mix(muted, rgb(token(body, "card")), 0.3)],
    ] as const;
    // The page diffs draw the page's own code tokens with every code theme.
    const colors = [...body.matchAll(/\n\s*--(code-[a-z]+):\s*(#[0-9a-f]{6});/g)].map(
      (m) => [m[1]!, rgb(m[2]!)] as const,
    );
    assert.ok(colors.length >= 9, `${selector} has too few --code-* tokens`);
    colors.push(["foreground", rgb(token(body, "foreground"))]);
    for (const [id, pair] of themes.flatMap((theme) => pairs(mode, theme.id))) {
      for (const [i, kind] of (["added", "removed"] as const).entries()) {
        const old = OLD_PAGE_TINTS[kind];
        const base = rgb(pair[i]!);
        const shares = tintShares(body, mode, id, kind);
        for (const [where, ground] of grounds) {
          const oldLine = mix([...old.line[0]], ground, old.line[1]);
          const oldWord = mix([...old.word[0]], oldLine, old.word[1]);
          const line = mix(base, ground, shares.tint);
          const word = mix(base, line, shares.word);
          for (const [name, c] of colors) {
            for (const [on, now, before] of [
              ["line", line, oldLine],
              ["word", word, oldWord],
            ] as const) {
              const [n, o] = [contrast(c, now), contrast(c, before)];
              assert.ok(
                n >= Math.min(o, 4.5),
                `${mode} ${id} ${kind} ${name} on a ${on}, ${where}: ${n.toFixed(2)} < ${o.toFixed(2)}`,
              );
            }
          }
        }
      }
    }
  }
});

void test("a changed word is clearly stronger than its line tint", () => {
  for (const [mode, selector] of MODES) {
    const body = block(selector);
    for (const id of ["skynet", "other"]) {
      for (const kind of ["added", "removed"] as const) {
        const { tint: line, word: share } = tintShares(body, mode, id, kind);
        const word = 1 - (1 - line) * (1 - share);
        assert.ok(word - line >= 0.1, `${mode} ${id} ${kind}: word ${word} vs line ${line}`);
      }
    }
  }
});

void test("a removed line in the editor reaches 4.5:1 on its tint", () => {
  const editor = source("../../features/submit/agentic-ide/review/editor.tsx");
  const m =
    /"\.cm-ide-del": \{[^}]*?color: "color-mix\(in srgb, var\(--foreground\) (\d+)%, transparent\)"/.exec(
      editor,
    );
  assert.ok(m, "the .cm-ide-del text color is not a foreground mix");
  const share = Number(m[1]) / 100;
  for (const s of surfaces()) {
    if (s.kind !== "removed" || s.where !== "code") continue;
    atLeastAA(contrast(mix(s.foreground, s.line, share), s.line), s.name);
  }
});

void test("diff markers are drawn at full opacity", () => {
  for (const path of [
    "../ui/repo-files/repo-files.tsx",
    "../../features/optimizations/components/BestVersionTab.tsx",
  ]) {
    const tags = [...source(path).matchAll(/<[a-z]+\b[^<>]*?(?:ADDED|REMOVED)_FG[^<>]*>/g)];
    assert.ok(tags.length > 0, `${path} draws no diff marker`);
    for (const [tag] of tags) assert.doesNotMatch(tag, /opacity/, `${path} fades a diff marker`);
  }
});

void test("the Skynet themes and unknown ids need no diff color rule", () => {
  assert.equal(diffColorRules("skynet", "skynet"), "");
  assert.equal(diffColorRules("nope", "nope"), "");
  // A dark theme id stored as the light theme is unknown in light mode.
  assert.equal(diffColorRules("dracula", "skynet"), "");
});

void test("DiffColorStyle overrides the globals.css diff variables for another theme", () => {
  const mixOf = (kind: string, share: number) =>
    `color-mix(in srgb, var(--diff-${kind}) ${share}%, transparent)`;
  const { light, dark } = THEME_DIFF_TINTS;
  assert.equal(
    diffColorRules("github", "dracula"),
    [
      "html:not(.dark){--diff-added:#1a7f37;--diff-removed:#cf222e;" +
        `--diff-added-bg:${mixOf("added", light.added.bg)};` +
        `--diff-added-emphasis:${mixOf("added", light.added.emphasis)};` +
        `--diff-removed-bg:${mixOf("removed", light.removed.bg)};` +
        `--diff-removed-emphasis:${mixOf("removed", light.removed.emphasis)};}`,
      "html.dark{--diff-added:#50fa7b;--diff-removed:#ff5555;" +
        `--diff-added-bg:${mixOf("added", dark.added.bg)};` +
        `--diff-added-emphasis:${mixOf("added", dark.added.emphasis)};` +
        `--diff-removed-bg:${mixOf("removed", dark.removed.bg)};` +
        `--diff-removed-emphasis:${mixOf("removed", dark.removed.emphasis)};}`,
    ].join("\n"),
  );
  // Every variable the rule sets is one globals.css declares, so a typo cannot slip through.
  for (const [selector, rule] of [
    [":root", diffColorRules("github", "skynet")],
    [".dark", diffColorRules("skynet", "dracula")],
  ] as const) {
    const names = [...rule.matchAll(/(--[a-z-]+):/g)].map((m) => m[1]!);
    assert.equal(names.length, 6);
    for (const name of names) token(block(selector), name.slice(2));
  }
});

void test("blue and orange replace the pair of every theme", () => {
  const rules = diffColorRules("skynet", "dracula", "blue-orange");
  for (const [mode, selector] of [
    ["light", "html:not(.dark)"],
    ["dark", "html.dark"],
  ] as const) {
    const rule = rules.split("\n").find((line) => line.startsWith(`${selector}{`));
    for (const color of BLUE_ORANGE_DIFF[mode]) assert.ok(rule?.includes(color), `${mode} ${color}`);
  }
  assert.equal(rules, diffColorRules("nope", "github", "blue-orange"));
});
