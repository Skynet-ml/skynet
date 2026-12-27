import test from "node:test";
import assert from "node:assert/strict";

import {
  DISPLAY_MATH_LANG,
  INLINE_MATH_MARK,
  codeBlockFileNames,
  codeBlockLabel,
  guessLanguage,
  isInlineImageSrc,
  isMathFence,
  isPlainLanguage,
  isSvgFence,
  openFenceStart,
  prepareMath,
  repairStreamingMarkdown,
  svgDataUrl,
  HEX_COLOR,
  isHexColor,
  parseFilePath,
  remoteImageHost,
} from "./markdown-source.ts";
import { fileIconId } from "../file-icons.ts";

const inline = (tex: string) => "`` " + INLINE_MATH_MARK + tex + " ``";

test("prepareMath turns display math on its own lines into a math fence", () => {
  const fence = "```" + DISPLAY_MATH_LANG;
  assert.equal(prepareMath("a\n$$\nx^2\n$$\nb"), `a\n${fence}\nx^2\n\`\`\`\nb`);
  assert.equal(prepareMath("\\[ \\frac{1}{2} \\]"), `${fence}\n\\frac{1}{2}\n\`\`\``);
});

test("prepareMath turns \\(…\\) and mid-line $$…$$ into inline math", () => {
  assert.equal(prepareMath("so \\(a+b\\) holds"), `so ${inline("a+b")} holds`);
  assert.equal(prepareMath("see $$x$$ here"), `see ${inline("x")} here`);
});

test("prepareMath keeps single dollars, code spans and code fences as they are", () => {
  assert.equal(prepareMath("costs $5 or $6"), "costs $5 or $6");
  assert.equal(prepareMath("run `echo $$x$$` now"), "run `echo $$x$$` now");
  const fenced = "```sh\necho $$PID$$\n```\n";
  assert.equal(prepareMath(fenced), fenced);
});

test("repairStreamingMarkdown cuts a link or image that has no full target yet", () => {
  assert.equal(repairStreamingMarkdown("See [the do"), "See ");
  assert.equal(repairStreamingMarkdown("See [docs](https://exa"), "See ");
  assert.equal(repairStreamingMarkdown("Look ![alt"), "Look ");
  assert.equal(
    repairStreamingMarkdown("See [docs](https://a.b) now"),
    "See [docs](https://a.b) now",
  );
});

test("repairStreamingMarkdown closes a dangling emphasis and drops a bare opener", () => {
  assert.equal(repairStreamingMarkdown("This is **bold"), "This is **bold**");
  assert.equal(repairStreamingMarkdown("This is *it"), "This is *it*");
  assert.equal(repairStreamingMarkdown("Next **"), "Next ");
  assert.equal(repairStreamingMarkdown("**done** and *ok*"), "**done** and *ok*");
});

test("repairStreamingMarkdown ignores list bullets, code spans and earlier paragraphs", () => {
  assert.equal(repairStreamingMarkdown("* one\n* two"), "* one\n* two");
  assert.equal(repairStreamingMarkdown("use `a*b` here"), "use `a*b` here");
  assert.equal(repairStreamingMarkdown("an *open\n\nnext"), "an *open\n\nnext");
});

test("repairStreamingMarkdown leaves an open code fence alone", () => {
  const open = "```py\nx = [1, **kw";
  assert.equal(repairStreamingMarkdown(open), open);
});

test("codeBlockLabel shows a language's display name and keeps unknown fences", () => {
  assert.equal(codeBlockLabel("html"), "HTML");
  assert.equal(codeBlockLabel("python"), "Python");
  assert.equal(codeBlockLabel("ts"), "TypeScript");
  assert.equal(codeBlockLabel("C++"), "C++");
  assert.equal(codeBlockLabel("zsh"), "Bash");
  assert.equal(codeBlockLabel("yml"), "YAML");
  assert.equal(codeBlockLabel("text"), "");
  assert.equal(codeBlockLabel("plaintext"), "");
  assert.equal(codeBlockLabel("brainfuck"), "brainfuck");
});

test("codeBlockFileNames finds the Files tab icon from a fence word or its language name", () => {
  const icon = (language: string) =>
    codeBlockFileNames(language).map(fileIconId).find((id) => id !== "file") ?? "file";
  // The fence word itself keeps a more specific icon than its language.
  assert.equal(codeBlockFileNames("tsx")[0], "code.tsx");
  assert.equal(icon("ts"), "typescript");
  assert.equal(icon("typescript"), "typescript");
  assert.equal(icon("Python"), "python");
  assert.equal(icon(" rust "), "rust");
  assert.equal(icon("javascript"), "javascript");
  assert.equal(icon("markdown"), "markdown");
  assert.equal(icon("zsh"), "console");
  assert.equal(icon("go"), "go");
  assert.equal(icon("brainfuck"), "file");
});

test("codeBlockLabel names ChatGPT's short aliases, and plain text fences stay plain", () => {
  assert.equal(codeBlockLabel("py"), "Python");
  assert.equal(codeBlockLabel("sh"), "Bash");
  assert.equal(codeBlockLabel("bash"), "Bash");
  assert.equal(codeBlockLabel("js"), "JavaScript");
  assert.equal(codeBlockLabel("txt"), "");
  for (const language of ["text", "txt", "plain", "plaintext", " TXT "])
    assert.equal(isPlainLanguage(language), true);
  for (const language of ["", "py", "html"]) assert.equal(isPlainLanguage(language), false);
});

test("openFenceStart finds a fence that is not closed yet", () => {
  assert.equal(openFenceStart("a\n```py\nx = 1"), 2);
  assert.equal(openFenceStart("```py\nx = 1\n```\n"), null);
  assert.equal(openFenceStart("```py\nx\n```\nafter"), null);
  assert.equal(openFenceStart("no code"), null);
});

test("isInlineImageSrc allows only inline raster images", () => {
  assert.equal(isInlineImageSrc("data:image/png;base64,AAAA"), true);
  assert.equal(isInlineImageSrc("https://a.b/c.png"), false);
  assert.equal(isInlineImageSrc("data:image/svg+xml;base64,AAAA"), false);
  assert.equal(isInlineImageSrc("http://a.b/c.png"), false);
  assert.equal(isInlineImageSrc("javascript:alert(1)"), false);
});

test("remoteImageHost names the host of an https image only", () => {
  assert.equal(remoteImageHost("https://img.example.com/a.png"), "img.example.com");
  assert.equal(remoteImageHost("http://a.b/c.png"), null);
  assert.equal(remoteImageHost("data:image/png;base64,AAAA"), null);
  assert.equal(remoteImageHost("javascript:alert(1)"), null);
  assert.equal(remoteImageHost("not a url"), null);
});

test("HEX_COLOR and isHexColor find six-digit colors only", () => {
  const found = (s: string) => [...s.matchAll(HEX_COLOR)].map((m) => m[2]);
  assert.deepEqual(found("Use #1A2b3C or #fff, not a#123456 or #1234567"), ["#1A2b3C"]);
  assert.deepEqual(found("#00ff00 first"), ["#00ff00"]);
  assert.equal(isHexColor("#00ff00"), true);
  assert.equal(isHexColor("#0f0"), false);
  assert.equal(isHexColor(" #00ff00"), false);
});

test("parseFilePath reads paths with a slash and an extension", () => {
  assert.deepEqual(parseFilePath("src/app.ts"), { path: "src/app.ts", line: null });
  assert.deepEqual(parseFilePath("src/app.ts:42"), { path: "src/app.ts", line: 42 });
  assert.deepEqual(parseFilePath("src/app.ts:4-9"), { path: "src/app.ts", line: 4 });
  assert.deepEqual(parseFilePath("/Users/me/a.py:3:7"), { path: "/Users/me/a.py", line: 3 });
  assert.deepEqual(parseFilePath("~/notes/todo.md"), { path: "~/notes/todo.md", line: null });
  assert.equal(parseFilePath("app.ts"), null);
  assert.equal(parseFilePath("src/app"), null);
  assert.equal(parseFilePath("https://a.b/c.ts"), null);
  assert.equal(parseFilePath("npm run build"), null);
});

test("parseFilePath reads a Windows drive path", () => {
  for (const [text, path, line] of [
    [String.raw`C:\Users\me\app\main.py:12`, String.raw`C:\Users\me\app\main.py`, 12],
    ["C:/Users/me/app/main.py", "C:/Users/me/app/main.py", null],
    [String.raw`c:\a.py:3:7`, String.raw`c:\a.py`, 3],
    [String.raw`C:\\Users\\me\\a.py:4-9`, String.raw`C:\\Users\\me\\a.py`, 4],
    [String.raw`C:\My Files\my app\main.py:3`, String.raw`C:\My Files\my app\main.py`, 3],
    [String.raw`C:\Users\Some One\a.py`, String.raw`C:\Users\Some One\a.py`, null],
    [String.raw`C:\My - Files (x86)\a.py`, String.raw`C:\My - Files (x86)\a.py`, null],
    [String.raw`C:\repo\.github\ci.yml`, String.raw`C:\repo\.github\ci.yml`, null],
    [String.raw`C:\Users\דנה\תיקייה שלי\קובץ.md:2`, String.raw`C:\Users\דנה\תיקייה שלי\קובץ.md`, 2],
  ] as const)
    assert.deepEqual(parseFilePath(text), { path, line }, text);
});

test("parseFilePath reads no other text with a colon as a drive path", () => {
  for (const text of [
    "C:main.py",
    "a:b.ts",
    "x://host/a.ts",
    "ab:/x/a.ts",
    "file:///C:/Users/me/a.ts",
    "javascript:/a.ts",
    "data:/a.ts",
    "C:/",
    String.raw`C:\Users\me`,
    String.raw`C:\src\*.ts`,
    String.raw`C:\Python\python.exe main.py`,
    String.raw`C:\bin\tool C:\app\main.py`,
    // A command with arguments. So a file name with a space is no link here.
    String.raw`C:\Python\python main.py`,
    String.raw`C:\Python\python src/main.py`,
    String.raw`C:\app\run.py --out d.json`,
    String.raw`C:\app\run.py --out x\d.json`,
    String.raw`C:\app\run -o x\d.json`,
    String.raw`C:\a.py --flag=x.json`,
    String.raw`C:\Program Files\app\run.sh --config a.yml`,
    String.raw`C:\a.py, b.py`,
    String.raw`C:\a.py, x\b.py`,
  ])
    assert.equal(parseFilePath(text), null, text);
});

test("prepareMath leaves a Windows link target as written", () => {
  for (const target of [String.raw`<C:\app\(a)\b.ts>`, String.raw`C:\app\(a)\b.ts`])
    for (const link of [`[m](${target})`, `[m]: ${target}`])
      assert.equal(
        prepareMath(`${link} and \\(x\\)`),
        `${link} and \`\` ${INLINE_MATH_MARK}x \`\``,
      );
  assert.equal(
    prepareMath(String.raw`[m](C:\a.py)\(x\)`),
    `${String.raw`[m](C:\a.py)`}\`\` ${INLINE_MATH_MARK}x \`\``,
  );
});

test("repairStreamingMarkdown looks only at prose after the last code fence", () => {
  const text = "```\na\n\nb *c\n```\nend *x";
  assert.equal(repairStreamingMarkdown(text), "```\na\n\nb *c\n```\nend *x*");
});

test("repairStreamingMarkdown closes a half-typed code span", () => {
  assert.equal(repairStreamingMarkdown("run `npm te"), "run `npm te`");
  assert.equal(repairStreamingMarkdown("run `a*b"), "run `a*b`");
  assert.equal(repairStreamingMarkdown("run `"), "run ");
  assert.equal(repairStreamingMarkdown("run `x` and `y`"), "run `x` and `y`");
  assert.equal(repairStreamingMarkdown("use ``a`b`` here"), "use ``a`b`` here");
  assert.equal(repairStreamingMarkdown("run ``a` b"), "run ``a` b``");
  assert.equal(repairStreamingMarkdown("type ``foo"), "type ``foo``");
  assert.equal(repairStreamingMarkdown("type ``"), "type ");
  assert.equal(repairStreamingMarkdown("a \\` b"), "a \\` b");
  assert.equal(repairStreamingMarkdown("a \\\\`b"), "a \\\\`b`");
  assert.equal(repairStreamingMarkdown("use ``a*b`` and *it"), "use ``a*b`` and *it*");
});

test("isMathFence and isSvgFence pick the fences that get a preview", () => {
  assert.equal(isMathFence("latex"), true);
  assert.equal(isMathFence("TeX"), true);
  assert.equal(isMathFence("math"), true);
  assert.equal(isMathFence(DISPLAY_MATH_LANG), false);
  assert.equal(isSvgFence("svg", "anything"), true);
  assert.equal(isSvgFence("xml", '  <svg xmlns="http://www.w3.org/2000/svg"/>'), true);
  assert.equal(isSvgFence("html", "<svg>"), true);
  assert.equal(isSvgFence("html", "<div><svg></svg></div>"), false);
  assert.equal(isSvgFence("xml", "<svgx/>"), false);
  assert.equal(isSvgFence("js", "<svg>"), false);
});

test("svgDataUrl encodes the markup so it cannot leave the data URL", () => {
  const url = svgDataUrl(' <svg><a href="#">x</a></svg>\n');
  assert.ok(url.startsWith("data:image/svg+xml;charset=utf-8,%3Csvg%20xmlns"), url);
  assert.ok(!/["<> ]/.test(url.slice(url.indexOf(","))), url);
});

test("svgDataUrl adds the SVG namespace only when the root has none", () => {
  const svg = (code: string) => decodeURIComponent(svgDataUrl(code).split(",")[1]!);
  assert.equal(
    svg("<svg><circle r='1'/></svg>"),
    `<svg xmlns="http://www.w3.org/2000/svg"><circle r='1'/></svg>`,
  );
  const own = '<svg viewBox="0 0 1 1" xmlns="http://www.w3.org/2000/svg"></svg>';
  assert.equal(svg(own), own);
});

test("svgDataUrl does not throw on a lone surrogate, also without toWellFormed", () => {
  // Firefox before 119 has no String.prototype.toWellFormed.
  const proto = String.prototype as { toWellFormed?: unknown };
  const saved = proto.toWellFormed;
  delete proto.toWellFormed;
  try {
    const url = svgDataUrl("<svg>\ud83d</svg><svg>\ude00</svg>");
    assert.equal(url.split("%EF%BF%BD").length - 1, 2, url);
    assert.ok(svgDataUrl("<svg>\ud83d\ude00</svg>").includes("%F0%9F%98%80"));
  } finally {
    proto.toWellFormed = saved;
  }
});

test("guessLanguage names an untagged fence only on a strong sign", () => {
  assert.equal(guessLanguage('{"a": [1, 2]}'), "json");
  assert.equal(guessLanguage("{not json"), "");
  assert.equal(guessLanguage("diff --git a/x b/x\n@@ -1 +1 @@"), "diff");
  assert.equal(guessLanguage("npm install\nnpm test"), "bash");
  assert.equal(guessLanguage("$ ls -la"), "bash");
  assert.equal(guessLanguage("def f(x):\n    return x"), "python");
  assert.equal(guessLanguage("from a.b import c"), "python");
  assert.equal(guessLanguage("interface A {\n  x: number;\n}"), "typescript");
  assert.equal(guessLanguage('import x from "y";\nconst a = 1;'), "javascript");
  assert.equal(guessLanguage("package main\n\nfunc main() {}"), "go");
  assert.equal(guessLanguage("fn main() {\n    let mut x = 1;\n}"), "rust");
  assert.equal(guessLanguage("SELECT id FROM users;"), "sql");
  assert.equal(guessLanguage(".a {\n  color: red;\n}"), "css");
  assert.equal(guessLanguage("name: app\nsteps:\n  - run: x"), "yaml");
  assert.equal(guessLanguage("<!DOCTYPE html>\n<html></html>"), "html");
  assert.equal(guessLanguage('<?xml version="1.0"?>\n<a/>'), "xml");
  assert.equal(guessLanguage("plain"), "");
  assert.equal(guessLanguage("Note: read this first.\nThen go on."), "");
  assert.equal(guessLanguage("make sure you select the files from the list"), "");
  assert.equal(guessLanguage(""), "");
  for (const prose of [
    "Select the rows from the table you want.",
    "cd into the folder and run it",
    "just run the tests again",
    "export the data please",
    "echo is a sound",
    "let x = 1 means x is one",
    "type Foo = bar",
    "Please let me know: number of rows",
    "function of x: string theory",
    "Error: file not found\nHint: check path",
    "TODO: fix\nNOTE: later",
    "Q: why?\nA: because",
    "Usage: foo\nOptions:",
    "from here import that",
    "class Notes:",
    "git push to the remote when done",
    "cd to the /tmp folder",
    "npm is great --really",
    "Steps:\n  - Install\n  - Run",
  ])
    assert.equal(guessLanguage(prose), "", prose);
  assert.equal(guessLanguage("cd ./app\nls -la"), "bash");
  assert.equal(guessLanguage("export FOO=1"), "bash");
  assert.equal(guessLanguage("type Id = string;"), "typescript");
  assert.equal(guessLanguage("const id: string = f();"), "typescript");
  assert.equal(guessLanguage("function f(): number {}"), "typescript");
  assert.equal(guessLanguage("let x = f(1);"), "javascript");
  assert.equal(guessLanguage("class A:\n    pass"), "python");
  assert.equal(guessLanguage("from os import path\nprint(path)"), "python");
  assert.equal(guessLanguage("git push origin main"), "bash");
  assert.equal(guessLanguage('git commit -m "fix the bug"'), "bash");
});
