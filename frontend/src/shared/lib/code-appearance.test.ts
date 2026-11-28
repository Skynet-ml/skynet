import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { DARK_THEMES, LIGHT_THEMES, codePalette, diffColors } from "./code-appearance.ts";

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
      const shares = {
        text: mixPercent(token(body, `diff-${kind}-text`)),
        tint: mixPercent(token(body, `diff-${kind}-bg`)),
        word: mixPercent(token(body, `diff-${kind}-emphasis`)),
      };
      assert.match(token(body, `diff-${kind}-text`), /var\(--foreground\)\)$/);
      for (const { id } of themes) {
        const base = rgb(diffColors(mode, id)[i]!);
        for (const [where, ground] of [
          ["page", page],
          ["code", rgb(codePalette(mode, id).bg)],
        ] as const) {
          const line = mix(base, ground, shares.tint);
          yield {
            name: `${mode} ${id} ${kind} on the ${where}`,
            mode,
            id,
            kind,
            where,
            foreground,
            text: mix(base, foreground, shares.text),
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

void test("a changed word is clearly stronger than its line tint", () => {
  for (const [, selector] of MODES) {
    const body = block(selector);
    for (const kind of ["added", "removed"]) {
      const line = mixPercent(token(body, `diff-${kind}-bg`));
      const word = 1 - (1 - line) * (1 - mixPercent(token(body, `diff-${kind}-emphasis`)));
      assert.ok(word - line >= 0.1, `${selector} ${kind}: word ${word} vs line ${line}`);
    }
  }
});

void test("a removed line in the editor reaches 4.5:1 on its tint", () => {
  const editor = source("../../features/submit/agentic-ide/review/editor.tsx");
  const m = /"\.cm-ide-del": \{[^}]*?color: "color-mix\(in srgb, var\(--foreground\) (\d+)%, transparent\)"/.exec(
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
