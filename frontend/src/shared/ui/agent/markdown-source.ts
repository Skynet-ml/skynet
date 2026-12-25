/**
 * Pure text steps that run on a chat message before the Markdown parser sees
 * it: math delimiters, the repair of a half-streamed tail, and small
 * helpers the renderer needs.
 */

/** Marks an inline code span that holds TeX, so the renderer draws math. */
export const INLINE_MATH_MARK = "";

/** The fence language {@link prepareMath} gives `$$…$$` and `\[…\]`: plain display math, no toggle. */
export const DISPLAY_MATH_LANG = "skynet-display-math";

const FENCE = /^ {0,3}(`{3,}|~{3,})/;

/** Split text into runs outside and inside fenced code blocks. */
function splitFences(text: string): Array<{ code: boolean; text: string; open?: boolean }> {
  const parts: Array<{ code: boolean; text: string; open?: boolean }> = [];
  let open: string | null = null;
  let buf = "";
  const flush = (code: boolean) => {
    if (buf) parts.push({ code, text: buf });
    buf = "";
  };
  for (const line of text.split(/(?<=\n)/)) {
    const fence = FENCE.exec(line)?.[1];
    if (open === null && fence) {
      flush(false);
      open = fence;
      buf = line;
    } else if (
      open !== null &&
      fence &&
      fence[0] === open[0] &&
      fence.length >= open.length &&
      line.trim() === fence
    ) {
      buf += line;
      flush(true);
      open = null;
    } else {
      buf += line;
    }
  }
  if (open !== null && buf) parts.push({ code: true, text: buf, open: true });
  else flush(false);
  return parts;
}

// Code spans come first in the alternation so math inside them stays code.
const MATH = /(`+)[\s\S]*?\1|\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)/g;

/**
 * Turn `$$…$$`, `\[…\]` and `\(…\)` into nodes the renderer draws as math:
 * a display formula on its own lines becomes a `math` fence, any other one
 * an inline code span with {@link INLINE_MATH_MARK}. A single `$` stays
 * text, because chat replies use it for money.
 */
export function prepareMath(text: string): string {
  if (!/\$\$|\\[[(]/.test(text)) return text;
  return splitFences(text)
    .map((part) =>
      part.code
        ? part.text
        : part.text.replace(
            MATH,
            (match, ticks, dollars, bracket, paren, offset: number, all: string) => {
              if (ticks) return match;
              const tex = String(dollars ?? bracket ?? paren).trim();
              if (!tex) return match;
              const before = all.slice(0, offset);
              const after = all.slice(offset + match.length);
              const ownLines = /(^|\n)[ \t]*$/.test(before) && /^[ \t]*(\n|$)/.test(after);
              if (paren === undefined && ownLines)
                return `\`\`\`${DISPLAY_MATH_LANG}\n${tex}\n\`\`\``;
              return `\`\` ${INLINE_MATH_MARK}${tex.replace(/\s+/g, " ")} \`\``;
            },
          ),
    )
    .join("");
}

// A footnote or a link definition can change a block far away from it, an image
// takes its gallery number from the whole message, and an HTML block can take in
// the fence or the blank lines after it.
const WHOLE_MESSAGE = /\[\^|\]:|!\[|^ {0,3}</m;

// A blank line, then a heading or plain text at the left edge: it ends every
// open list, quote, table and paragraph. A list marker can continue a list.
const BLOCK_CUT = /\n[ \t]*\n(?=#{1,6} |(?!\d{1,9}[.)](?:\s|$)|\*(?:\s|$))[\p{L}\p{N}*_`"'(])/gu;

/**
 * Split Markdown at places where the parts parse the same alone as together, so
 * a streaming reply parses only its last part again. A message with syntax that
 * reaches across blocks stays whole.
 */
export function splitBlocks(text: string): string[] {
  const blocks: string[] = [];
  let prose = "";
  const flush = () => {
    if (prose.trim()) blocks.push(prose);
    prose = "";
  };
  for (const part of splitFences(text)) {
    if (!part.code) {
      if (WHOLE_MESSAGE.test(part.text)) return [text];
      let last = 0;
      for (const cut of part.text.matchAll(BLOCK_CUT)) {
        const end = cut.index + cut[0].length;
        prose += part.text.slice(last, end);
        flush();
        last = end;
      }
      prose += part.text.slice(last);
      continue;
    }
    // CommonMark reads these fences in another way than splitFences does.
    if (/^ *`{3,}[^`\n]*`/.test(part.text) || (part.text.startsWith(" ") && /\n\S/.test(part.text)))
      return [text];
    if (part.text.startsWith(" ")) {
      prose += part.text;
      continue;
    }
    flush();
    blocks.push(part.text);
  }
  flush();
  return blocks.length > 1 ? blocks : [text];
}

/**
 * Find the inline code spans by the CommonMark rule: a run of n backticks
 * opens a span, and the next run of exactly n backticks closes it.
 *
 * Args:
 *   text: Markdown prose with no code fence in it.
 *
 * Returns:
 *   The text with each closed span cut out, and the span that has no
 *   closer yet (its start index and run length), or null.
 */
function scanCodeSpans(text: string): {
  text: string;
  open: { at: number; size: number } | null;
} {
  let out = "";
  let i = 0;
  while (i < text.length) {
    // As in CommonMark, `\` escapes only ASCII punctuation, so `\\` then a backtick opens a span.
    if (text[i] === "\\" && /[!-/:-@[-`{-~]/.test(text[i + 1] ?? "")) {
      out += text.slice(i, i + 2);
      i += 2;
      continue;
    }
    if (text[i] !== "`") {
      out += text[i];
      i += 1;
      continue;
    }
    let size = 1;
    while (text[i + size] === "`") size += 1;
    const closers = new RegExp(`(?<!\`)\`{${size}}(?!\`)`, "g");
    closers.lastIndex = i + size;
    const close = closers.exec(text);
    if (!close) return { text: out, open: { at: i, size } };
    i = close.index + size;
  }
  return { text: out, open: null };
}

/**
 * Fix the end of a reply that is still streaming, so half-typed syntax does
 * not flash: drop a link or image whose `[` has no full target yet, and
 * close a dangling inline code span, `*` or `**`. An open code fence stays
 * as it is: the parser already reads it as a code block to the end.
 */
export function repairStreamingMarkdown(text: string): string {
  const last = splitFences(text).at(-1);
  if (!last || last.code) return text;
  const prose = last.text;
  const blank = prose.search(/\n[ \t]*\n(?![\s\S]*\n[ \t]*\n)/);
  const head = text.slice(0, text.length - prose.length) + (blank < 0 ? "" : prose.slice(0, blank));
  let tail = blank < 0 ? prose : prose.slice(blank);

  tail = tail.replace(/!?\[[^\]\n]*(\]\([^)\n]*)?$/, "");
  // Close the code span first, so a `*` inside it does not count as emphasis below.
  const span = scanCodeSpans(tail).open;
  if (span) {
    const run = "`".repeat(span.size);
    if (!tail.slice(span.at + span.size).trim()) tail = tail.slice(0, span.at);
    else tail = `${tail}${tail.endsWith("`") ? " " : ""}${run}`;
  }
  const plain = scanCodeSpans(tail)
    .text.replace(/^[ \t]*[*+-][ \t]+/gm, "")
    .replace(/^[ \t]*(\*[ \t]*){3,}$/gm, "");
  const strong = (plain.match(/\*\*/g) ?? []).length;
  const single = (plain.replace(/\*\*/g, "").match(/\*/g) ?? []).length;
  // A closer after a space does not close, so the tail's end space goes first.
  if (strong % 2)
    tail = /\*\*\s*$/.test(tail) ? tail.replace(/\*\*\s*$/, "") : `${tail.trimEnd()}**`;
  if (single % 2)
    tail = /(^|[^*])\*\s*$/.test(tail) ? tail.replace(/\*\s*$/, "") : `${tail.trimEnd()}*`;
  return head + tail;
}

/** Whether the text ends inside a code fence that is not closed yet. */
export function endsInOpenFence(text: string): boolean {
  return splitFences(text).at(-1)?.open === true;
}

// Display names for fence languages, as the Codex app shows them in a code block header.
const LANGUAGE_NAMES: Record<string, string> = {
  arduino: "Arduino",
  bash: "Bash",
  c: "C",
  cpp: "C++",
  csharp: "C#",
  css: "CSS",
  diff: "Diff",
  go: "Go",
  graphql: "GraphQL",
  http: "HTTP",
  ini: "INI",
  java: "Java",
  javascript: "JavaScript",
  json: "JSON",
  kotlin: "Kotlin",
  latex: "LaTeX",
  less: "Less",
  lua: "Lua",
  makefile: "Makefile",
  math: "Math",
  markdown: "Markdown",
  mermaid: "Mermaid",
  objectivec: "Objective-C",
  perl: "Perl",
  php: "PHP",
  "php-template": "PHP template",
  plaintext: "",
  python: "Python",
  "python-repl": "Python REPL",
  r: "R",
  ruby: "Ruby",
  rust: "Rust",
  scss: "SCSS",
  shell: "Shell",
  sql: "SQL",
  svg: "SVG",
  swift: "Swift",
  typescript: "TypeScript",
  vbnet: "Visual Basic .NET",
  wasm: "WebAssembly",
  xml: "XML",
  yaml: "YAML",
};

const LANGUAGE_ALIASES: Record<string, string> = {
  "c#": "csharp",
  "c++": "cpp",
  cs: "csharp",
  gql: "graphql",
  js: "javascript",
  jsx: "javascript",
  md: "markdown",
  objc: "objectivec",
  patch: "diff",
  py: "python",
  rb: "ruby",
  rs: "rust",
  sh: "bash",
  tex: "latex",
  plain: "plaintext",
  text: "plaintext",
  ts: "typescript",
  tsx: "typescript",
  txt: "plaintext",
  vb: "vbnet",
  yml: "yaml",
  zsh: "bash",
};

/**
 * The title a code block shows: a known language's display name, else the
 * fence's first word. "" means plain text or no language, so the caller
 * shows its own localized title.
 */
export function codeBlockLabel(language: string): string {
  const key = language.trim().toLowerCase();
  if (key === "html") return "HTML";
  const name = LANGUAGE_NAMES[LANGUAGE_ALIASES[key] ?? key];
  return name ?? language;
}

// A language's usual file extension, where it differs from its name, so the
// code block shows the Files tab's icon for that language.
const LANGUAGE_EXTENSIONS: Record<string, string> = {
  bash: "sh",
  csharp: "cs",
  javascript: "js",
  kotlin: "kt",
  markdown: "md",
  plaintext: "txt",
  python: "py",
  ruby: "rb",
  rust: "rs",
  shell: "sh",
  typescript: "ts",
};

/** A file name whose Files-tab icon fits a fence's language: the fence word first ("tsx"), then its language's extension. */
export function codeBlockFileNames(language: string): string[] {
  const key = language.trim().toLowerCase();
  const canonical = LANGUAGE_ALIASES[key] ?? key;
  return [`code.${key}`, `code.${LANGUAGE_EXTENSIONS[canonical] ?? canonical}`];
}

/** Whether a fence is plain text, such as ASCII art: no colours and no wrap, as in ChatGPT. */
export function isPlainLanguage(language: string): boolean {
  const key = language.trim().toLowerCase();
  return (LANGUAGE_ALIASES[key] ?? key) === "plaintext";
}

const DATA_IMAGE = /^data:image\/(png|jpeg|jpg|webp|gif|avif);base64,/i;

/** Whether an image source is an inline raster image, the only kind chat loads by itself. */
export function isInlineImageSrc(src: string): boolean {
  return DATA_IMAGE.test(src);
}

const MATH_FENCES = new Set(["latex", "math", "tex"]);

/** Whether a fence holds TeX that renders as display math with a source toggle. */
export function isMathFence(language: string): boolean {
  return MATH_FENCES.has(language.toLowerCase());
}

/** Whether a fence holds an SVG image: an `svg` fence, or an `xml` or `html` one that starts with `<svg`. */
export function isSvgFence(language: string, code: string): boolean {
  const key = language.toLowerCase();
  if (key === "svg") return true;
  return (key === "xml" || key === "html") && /^<svg[\s>]/i.test(code.trimStart());
}

const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/g;

/**
 * The SVG as a data URL for an `<img>`, where its scripts and links never run.
 * An `<img>` shows no SVG without the SVG namespace, so a root `<svg>` with none gets it.
 */
export function svgDataUrl(code: string): string {
  // encodeURIComponent throws on a lone surrogate, so that one becomes U+FFFD first.
  // A regex, not toWellFormed(): Firefox before 119 has no such method.
  const svg = code
    .replace(LONE_SURROGATE, "\uFFFD")
    .trim()
    .replace(/<svg\b(?![^>]*\sxmlns=)/i, '<svg xmlns="http://www.w3.org/2000/svg"');
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}

const SHELL_COMMAND =
  /^(sudo|npm|npx|pnpm|yarn|pip3?|uv|git|cd|ls|curl|wget|brew|docker|kubectl|export|echo|mkdir|chmod|cargo|just)( |$)/;
// Function words that prose has and a command line almost never has outside its quotes.
const PROSE_WORD = /(^|\s)(the|to|is|are|and|when|then|into|you|your)(?=\s|$)/i;
// A flag, a path, an assignment, or a package manager or git with a known subcommand.
const SHELL_SIGN =
  /\s--?\w|\s(\.\/|\/|~|\$)|\w+=|^(sudo )?npx \S|^(sudo )?(npm|pnpm|yarn|pip3?|uv|git|brew|docker|kubectl|cargo) (install|add|i|ci|run|exec|init|build|test|clone|status|commit|push|pull|checkout|log|diff|ps|apply|get)\b/;

// Each rule needs a strong sign of its language, so prose in an untagged fence stays plain.
const GUESSES: Array<[string, (code: string) => boolean]> = [
  ["diff", (c) => /^(diff --git |@@ -\d)/m.test(c) || /^--- .*\n\+\+\+ /m.test(c)],
  [
    "json",
    (c) => {
      if (!/^[[{]/.test(c)) return false;
      try {
        JSON.parse(c);
        return true;
      } catch {
        return false;
      }
    },
  ],
  ["xml", (c) => /^<\?xml\b|^<svg[\s>]/i.test(c)],
  [
    "html",
    (c) =>
      /^<(!doctype html|html|head|body|div|span|p|a|ul|ol|table|section|main|form)[\s>]/i.test(c),
  ],
  [
    "bash",
    (c) => {
      if (/^(\$ |#!.*\b(ba|z)?sh\b)/.test(c)) return true;
      // Words like "cd", "echo" or "just" also start prose, so the first line must look like a command.
      const lines = c.split("\n").filter((l) => l.trim() && !/^\s*#/.test(l));
      return (
        lines.length > 0 &&
        lines.every(
          (l) =>
            SHELL_COMMAND.test(l.trim()) && !PROSE_WORD.test(l.replace(/(["'])[^"'\n]*\1/g, "")),
        ) &&
        SHELL_SIGN.test(lines[0]!.trim())
      );
    },
  ],
  [
    "python",
    (c) =>
      // A class needs an indented body, and a one-word module import needs a next line, as prose has neither.
      /^\s*(def \w+\(.*\)( -> .+)?:|class \w+(\(.*\))?:[ \t]*\n[ \t]+\S|from (\w+\.)+\w+ import |from \w+ import .*\n|import \w+(\.\w+)*\s*$|if __name__ ==|elif .+:)/m.test(
        c,
      ),
  ],
  [
    "typescript",
    (c) =>
      /^\s*(export )?(interface \w+(<.*>)?( extends [^{\n]+)? \{|type \w+(<.*>)? = [^\n]*[;{|&<[=>'"]|enum \w+ \{)/m.test(
        c,
      ) ||
      /^\s*(export )?((const|let) \w+|function \w*\([^)\n]*\)?): (string|number|boolean|unknown)\b/m.test(
        c,
      ),
  ],
  [
    "javascript",
    (c) =>
      /^\s*(import .+ from ['"]|export (default|const|function)|function \w*\(|console\.log\()/m.test(
        c,
      ) ||
      (/^\s*(const|let|var) \w+ = /m.test(c) && /[;{}()]|=>/.test(c)),
  ],
  ["go", (c) => /^package \w+$/m.test(c) || /^func (\(.+\) )?\w+\(/m.test(c)],
  ["rust", (c) => /^\s*(pub )?fn \w+(<.*>)?\(/m.test(c) || /\blet mut \w+/.test(c)],
  [
    "sql",
    (c) =>
      /^\s*(SELECT\b[\s\S]*\bFROM\b|INSERT INTO\b|UPDATE \w+ SET\b|DELETE FROM\b|CREATE (TABLE|INDEX|VIEW)\b)/.test(
        c,
      ),
  ],
  ["css", (c) => /^[.#@:\w][^{}\n;=()]*\{\s*[\w-]+\s*:[^;{}]+;/.test(c)],
  [
    "yaml",
    (c) => {
      const lines = c.split("\n").filter((l) => l.trim() && !/^\s*#/.test(l));
      return (
        lines.length >= 2 &&
        /^[\w.-]+:( |$)/.test(lines[0]!) &&
        lines.every((l) => /^\s*(- .*|-$|[\w.-]+:( .*)?)$/.test(l)) &&
        // Prose like "Error: x" then "Hint: y" also has key lines, so YAML needs nesting.
        lines.some((l) => /^\s+\S/.test(l) || /^\s*- [\w.-]+:( |$)/.test(l)) &&
        // A heading over a bullet list has one key, so YAML needs two.
        lines.filter((l) => /^\s*(- )?[\w.-]+:( |$)/.test(l)).length >= 2
      );
    },
  ],
];

/**
 * Guess the language of a fence that has no tag, as Codex does with
 * highlight.js `highlightAuto`. "" means no strong sign, so the block stays plain.
 *
 * Args:
 *   code: The fence's text.
 *
 * Returns:
 *   A fence language name, such as "python", or "".
 */
export function guessLanguage(code: string): string {
  const text = code.trim();
  if (!text) return "";
  return GUESSES.find(([, test]) => test(text))?.[0] ?? "";
}

/** The host of a remote image the reader may choose to load: https only. Null for anything else. */
export function remoteImageHost(src: string): string | null {
  try {
    const url = new URL(src);
    return url.protocol === "https:" && url.hostname ? url.hostname : null;
  } catch {
    return null;
  }
}

/** A six-digit hex color in prose, as Codex marks it: at the start or after a space, then a word end. */
export const HEX_COLOR = /(^|\s)(#[\da-fA-F]{6})(?!\w)/g;

/** Whether inline code holds only a six-digit hex color, which gets a swatch. */
export function isHexColor(text: string): boolean {
  return /^#[\da-fA-F]{6}$/.test(text);
}

// As in Claude: path segments with at least one "/", a file name with an extension, then an optional
// ":line", ":line-end" or ":line:column". A leading "/" or "~/" is allowed; a URL has ":" and fails.
const FILE_PATH =
  /^((?:~?\/)?(?:[\w@~+%.()[\]-]+\/)+[\w@~+%.()[\]-]*\.\w[\w.-]*)(?::(\d+)(?:-\d+|:\d+)?)?$/;

/** Read inline code as a file path with an optional line, or null when it is not one. */
export function parseFilePath(text: string): { path: string; line: number | null } | null {
  const m = FILE_PATH.exec(text);
  if (!m?.[1]) return null;
  return { path: m[1], line: m[2] ? Number(m[2]) : null };
}
