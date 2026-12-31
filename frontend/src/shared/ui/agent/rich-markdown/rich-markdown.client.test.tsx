/*
 * Checks the composer's rich Markdown editor: the Markdown round trip, the
 * typed shortcuts, the keys, and the selection toolbar.
 * rich-markdown.render.test.ts spawns it through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { EditorState, TextSelection } from "prosemirror-state";
import type { EditorView } from "prosemirror-view";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { type ModelParts } from "../model-parts";
import type { ModelTag } from "../types";
import type { EditorPaint } from "./editor";
import {
  escapeText,
  normalizeLink,
  parseDraft,
  parseMarkdown,
  schema,
  serializeMarkdown,
  serializeTagged,
} from "./markdown";
import { enterIsEditing } from "./rules";

// prosemirror-keymap reads the platform when it loads, before jsdom replaces navigator.
const mod = /Mac|iP(hone|[oa]d)/.test(globalThis.navigator?.platform ?? "") ? "metaKey" : "ctrlKey";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
// ProseMirror measures the caret; jsdom has no layout, so every box is empty.
const emptyRect = () => ({ x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 });
for (const proto of [dom.window.Range.prototype, dom.window.Element.prototype] as never[]) {
  Object.assign(proto, { getClientRects: () => [], getBoundingClientRect: emptyRect });
}
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { RichMarkdownEditor } = await import("./editor");
const { msg } = await import("@/shared/lib/messages");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");

after(() => dom.window.close());

const roundTrip = (text: string) => serializeMarkdown(parseMarkdown(text));

void test("Markdown drafts survive the editor unchanged", () => {
  for (const text of [
    "plain text",
    "**bold** and *italic* and ~~gone~~ and `code`",
    "# Title\n\nbody",
    "- one\n- two\n  - nested",
    "1. first\n2. second",
    "> quoted",
    "```py\nprint(1)\n```",
    "[docs](https://example.com)",
    "line one\nline two",
    "see @src/a_b.py now",
  ])
    assert.equal(roundTrip(text), text);
});

/** A text with its parts in ⟦ ⟧. */
const show = (text: string, parts: ModelParts) =>
  [...parts]
    .reverse()
    .reduce((out, [a, b]) => `${out.slice(0, a)}⟦${out.slice(a, b)}⟧${out.slice(b)}`, text);

function read(marked: string): [string, ModelParts] {
  const start = marked.indexOf("⟦");
  const end = marked.indexOf("⟧") - 1;
  return [marked.replace(/[⟦⟧]/g, ""), [[start, end]]];
}

void test("the places that the user did not write survive the editor", () => {
  for (const marked of [
    "⟦/name Alpha⟧",
    "> ⟦Deploy with $deploy now?⟧\n\nyes",
    "> ⟦Open @src/a_b.py or a.b-c?⟧\n\nmine @src/a_b.py",
    "- ⟦/a⟧\n- /b",
    "1. mine\n2. ⟦5 things: x⟧",
    "```py\n⟦$deploy⟧ mine\n```",
    "`⟦$deploy⟧` $deploy",
    "**⟦/tmp⟧** and *mine*",
    "$dep⟦loy⟧ x",
    "😀 ⟦😀 /x⟧ 😀",
    "a ⟦/x⟧\nb",
    "> ⟦*Best* of [a](https://example.com/x) &amp; <b>?⟧ mine",
  ]) {
    const [text, parts] = read(marked);
    const sent = serializeTagged(parseMarkdown(text, [], parts));
    const plain = serializeTagged(parseMarkdown(text));
    assert.equal(sent.text, plain.text);
    assert.deepEqual(plain.parts, []);
    // Each name character of the part stays in a part.
    const inPart = (at: number) => sent.parts.some(([a, b]) => at >= a && at < b);
    if (sent.text === text) {
      for (let i = parts[0]![0]; i < parts[0]![1]; i++)
        if (/[\w$@/]/.test(text[i]!)) assert.ok(inPart(i), show(sent.text, sent.parts));
    } else assert.ok(sent.parts.length, marked);
  }
  assert.equal(
    (({ text, parts }) => show(text, parts))(serializeTagged(parseMarkdown(...([...read("> ⟦Use $deploy now?⟧\n\nyes $deploy")].toSpliced(1, 0, []) as [string, [], ModelParts])))),
    "> ⟦Use $deploy now?⟧\n\nyes $deploy",
  );
});

void test("text that the user types in a model's name is part of it, and next to it is the user's", async () => {
  const [text, parts] = read("⟦/name⟧ x");
  const at = async (pos: number, typed: string) => {
    const editor = await mount(text, [], parts);
    await editor.select(pos, pos);
    await editor.type(typed);
    const record = editor.records.at(-1);
    await editor.unmount();
    return record;
  };
  assert.equal(await at(3, "zz"), "⟦/nzzame⟧ x");
  assert.equal(await at(6, "zz"), "⟦/name⟧zz x");
  assert.equal(await at(1, "zz "), "zz ⟦/name⟧ x");
  const editor = await mount(text, [], parts);
  await editor.select(1, 6);
  await editor.type("/name");
  assert.equal(editor.records.at(-1), "/name x");
  await editor.press("z", { [mod]: true });
  assert.equal(editor.records.at(-1), "⟦/name⟧ x");
  await editor.unmount();
});

void test("a name that the user did not write in a field of a node stays so after the user's edits", async () => {
  const image = "![$deploy](https://a.com/$deploy \"$deploy\")";
  // Each row: the draft, the text that the user replaces with their own, and what goes out.
  for (const [marked, old, to] of [
    ["⟦```$deploy\ncode\n```⟧", "code", "⟦```$deploy⟧\nmy $mine\n```"],
    ["⟦```@deploy\ncode\n```⟧", "code", "⟦```@deploy⟧\nmy $mine\n```"],
    ["⟦```/deploy\ncode\n```⟧", "code", "⟦```/deploy⟧\nmy $mine\n```"],
    ["⟦```$deploy⟧\ncode\n```", "code", "⟦```$deploy⟧\nmy $mine\n```"],
    ["⟦```$deploy\n```⟧", "", "⟦```$deploy⟧\nmy $mine\n```"],
    // The link goes away with all of its text, and an edit inside of it is of the link.
    ["⟦[docs](https://a.com/$deploy)⟧", "docs", "my $mine"],
    ["⟦[docs](https://a.com/$deploy)⟧", "oc", "⟦[dmy $mines](https://a.com/$deploy)⟧"],
    ['⟦[docs](https://a.com "$deploy")⟧', "oc", '⟦[dmy $mines](https://a.com "$deploy")⟧'],
    [`⟦${image}⟧ x`, "x", `⟦${image}⟧ my $mine`],
    ["1. ⟦$deploy⟧\n2. x", "x", "1. ⟦$deploy⟧\n2. my $mine"],
    // The user's own fields stay the user's.
    ["```$deploy\ncode\n```\n\n⟦x⟧", "code", "```$deploy\nmy $mine\n```\n\n⟦x⟧"],
    ["[docs](https://a.com/$deploy) ⟦x⟧", "x", "[docs](https://a.com/$deploy) my $mine"],
  ] as const) {
    const [text, parts] = read(marked);
    const editor = await mount(text, [], parts);
    let at = 1;
    editor.view.state.doc.descendants((node, pos) => {
      if (old && node.text?.includes(old)) at = pos + node.text.indexOf(old);
    });
    await editor.select(at, at + old.length);
    await editor.type("my $mine");
    assert.equal(editor.records.at(-1), to, marked);
    await editor.unmount();
  }
});

void test("plain text that looks like syntax stays plain", () => {
  assert.equal(roundTrip("2 * 3 = 6"), "2 * 3 = 6");
  assert.equal(roundTrip("snake_case_name"), "snake_case_name");
  assert.equal(escapeText("# not a heading", true), "\\# not a heading");
  assert.equal(escapeText("# mid line", false), "# mid line");
  assert.equal(escapeText("1. item", true), "1\\. item");
  assert.equal(escapeText("*stars*", false), "\\*stars\\*");
  assert.equal(escapeText("[a](b)", false), "\\[a](b)");
});

void test("a link must be HTTP or HTTPS, and mailto only where allowed", () => {
  assert.equal(normalizeLink("example.com"), "https://example.com");
  assert.equal(normalizeLink(" http://a.test/x "), "http://a.test/x");
  assert.equal(normalizeLink("javascript:alert(1)"), null);
  assert.equal(normalizeLink("two words"), null);
  assert.equal(normalizeLink(""), null);
  assert.equal(normalizeLink("mailto:a@b.test"), null);
  assert.equal(normalizeLink("mailto:a@b.test", true), "mailto:a@b.test");
});

/**
 * Tell whether Enter edits a draft with the caret at the end of its text.
 *
 * Args:
 *   text: the Markdown draft, or the text of one plain paragraph.
 *   plain: keep the text as typed instead of parsing it.
 *
 * Returns:
 *   What enterIsEditing says for that caret.
 */
function enterEditsAtEnd(text: string, plain = false): boolean {
  const doc = plain
    ? schema.node("doc", null, [schema.node("paragraph", null, [schema.text(text)])])
    : parseMarkdown(text);
  const state = EditorState.create({ doc });
  return enterIsEditing(state.apply(state.tr.setSelection(TextSelection.atEnd(doc))));
}

void test("Enter sends in plain text and edits in lists, code and fence lines", () => {
  assert.equal(enterEditsAtEnd("hello"), false);
  assert.equal(enterEditsAtEnd("# Title"), false);
  assert.equal(enterEditsAtEnd("- item"), true);
  assert.equal(enterEditsAtEnd("```\ncode\n```"), true);
  // A typed `---` or fence line is still a paragraph until Enter turns it into a block.
  assert.equal(enterEditsAtEnd("---", true), true);
  assert.equal(enterEditsAtEnd("```ts", true), true);
});

type EditorElement = HTMLElement & { pmView: EditorView };

/**
 * Mount the editor with a draft kept in state.
 *
 * Args:
 *   initial: the first draft.
 *   initialTags: its tagged models.
 *   initialParts: the places in it that the user did not write.
 *   paint: the names that show as tokens.
 *
 * Returns:
 *   The editor element, the drafts, tags and model places it sent, and helpers to type, press and unmount.
 */
async function mount(
  initial: string,
  initialTags: ModelTag[] = [],
  initialParts: ModelParts = [],
  paint?: EditorPaint,
  source = false,
) {
  const drafts: string[] = [];
  const sentTags: ModelTag[][] = [];
  const records: string[] = [];
  function Host() {
    const [{ value, tags, parts }, setDraft] = React.useState({
      value: initial,
      tags: initialTags,
      parts: initialParts,
    });
    return (
      <RichMarkdownEditor
        value={value}
        tags={tags}
        parts={parts}
        onChange={(text, sent, next) => {
          drafts.push(text);
          sentTags.push(sent);
          records.push(show(text, next));
          setDraft({ value: text, tags: sent, parts: next });
        }}
        placeholder="Ask"
        source={source}
        paint={paint}
      />
    );
  }
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      <LocaleProvider initialLocale="en">
        <Host />
      </LocaleProvider>,
    );
  });
  const editor = container.querySelector(".ProseMirror") as EditorElement;
  const view = editor.pmView;
  return {
    editor,
    view,
    drafts,
    sentTags,
    records,
    // Types as the browser does: each character goes through the input rules.
    type: async (text: string) => {
      for (const ch of text)
        await React.act(async () => {
          const { from, to } = view.state.selection;
          const insert = () => view.state.tr.insertText(ch, from, to);
          const handled = view.someProp("handleTextInput", (f) => f(view, from, to, ch, insert));
          if (!handled) view.dispatch(insert());
        });
    },
    insert: async (node: ReturnType<typeof schema.text>) => {
      await React.act(async () => view.dispatch(view.state.tr.replaceSelectionWith(node, false)));
    },
    press: async (key: string, init?: KeyboardEventInit) => {
      const event = new dom.window.KeyboardEvent("keydown", {
        key,
        bubbles: true,
        cancelable: true,
        ...init,
      });
      await React.act(async () => {
        editor.dispatchEvent(event);
      });
      return event;
    },
    select: async (from: number, to: number) => {
      await React.act(async () => {
        view.focus();
        view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, from, to)));
      });
    },
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

void test("typed Markdown turns into formatting and the draft keeps the syntax", async () => {
  const editor = await mount("");
  await editor.type("say **hi** to `x`");
  const html = editor.editor.innerHTML;
  const draft = editor.drafts.at(-1);
  await editor.unmount();
  assert.match(html, /<strong>hi<\/strong>/);
  assert.match(html, /<code>x<\/code>/);
  assert.equal(draft, "say **hi** to `x`");
});

const { link, model_tag } = schema.marks;
const tag = { value: "gpt-6", label: "GPT-6" };
/** Parts of a row that no input rule makes. */
const NODES: Record<string, ReturnType<typeof schema.text>> = {
  LINK: schema.text("@a", [link.create({ href: "https://x.co" })]),
  BARE: schema.text("https://x.co", [link.create({ href: "https://x.co" })]),
  TAG: schema.text("@GPT-6", [model_tag.create({ tag, text: "@GPT-6" })]),
};

/** Type a row: a part of `NODES` goes in as a node, and a line end as Shift-Enter. */
async function typeRow(editor: Awaited<ReturnType<typeof mount>>, row: string) {
  for (const part of row.split(/(LINK|BARE|TAG|\n)/)) {
    if (part === "\n") await editor.press("Enter", { shiftKey: true });
    else if (NODES[part]) await editor.insert(NODES[part]);
    else await editor.type(part);
  }
}

void test("a typed sign in the path of a mention stays text, and each other format still works", async () => {
  const rows: Array<[string, string, RegExp?]> = [
    ["see @src/__init__.py ok", "see @src/__init__.py ok"],
    ["@lib/_x_/y.ts and @src/__tests__ ok", "@lib/_x_/y.ts and @src/__tests__ ok"],
    ["_see @src/foo_ ok", "\\_see @src/foo_ ok"],
    ["(@src/__init__.py) ok", "(@src/\\_\\_init\\_\\_.py) ok"],
    ["read @a*b*.md and @c/~d~ ok", "read @a*b*.md and @c/~d~ ok"],
    ["read @src/*.ts and *now* ok", "read @src/*.ts and *now* ok", /<em>now<\/em>/],
    ["_word_ and __bold__ ok", "*word* and **bold** ok", /<em>word<\/em>.*<strong>bold<\/strong>/],
    ["see @src/a_b.py _now_ ok", "see @src/a_b.py *now* ok", /<em>now<\/em>/],
    ["*see @src/a_b.py* ok", "*see @src/a_b.py* ok", /<em>see @src\/a_b\.py<\/em>/],
    ["~~see @src/a_b.py~~ ok", "~~see @src/a_b.py~~ ok", /<s>|<del>/],
    ["read @a~~b~~ and @src/`b` ok", "read @a~~b~~ and @src/`b` ok", /<code>b<\/code>/],
    ["see\n@src/__init__.py ok", "see\n@src/__init__.py ok"],
    // An `@` in a mail address, a folder, a URL, code, a link or a model tag is no mention.
    ["_ask me@x.co_ ok", "*ask me@x.co* ok", /<em>ask me@x\.co<\/em>/],
    ["src/@a/_b_ ok", "src/@a/*b* ok", /<em>b<\/em>/],
    ["foo_@a/_b_ ok", "foo\\_@a/*b* ok", /<em>b<\/em>/],
    ["https://x.co/?q=@a/_b_ ok", "https://x.co/?q=@a/*b* ok", /<em>b<\/em>/],
    ["_see https://x.co/?q=@a_ ok", "*see https://x.co/?q=@a* ok", /<em>see/],
    ["`@x`(_word_) ok", "`@x`(*word*) ok", /<em>word<\/em>/],
    ["`@x`-**b** ok", "`@x`-**b** ok", /<strong>b<\/strong>/],
    ["`@app.x`/*w* ok", "`@app.x`/*w* ok", /<em>w<\/em>/],
    ["LINK(_word_) ok", "[@a](https://x.co)(*word*) ok", /<em>word<\/em>/],
    ["TAG(*fast*) ok", "@GPT-6(*fast*) ok", /<em>fast<\/em>/],
    ["_ask TAG_ ok", "*ask @GPT-6* ok", /<em>ask/],
  ];
  for (const [typed, draft, format] of rows) {
    const editor = await mount("");
    await typeRow(editor, typed);
    const html = editor.editor.innerHTML;
    const written = editor.drafts.at(-1);
    await editor.unmount();
    assert.equal(written, draft, typed);
    if (format) assert.match(html, format, typed);
    else assert.doesNotMatch(html, /<(em|strong|s|del)>/, typed);
  }
});

/** The forms of a path in a draft. A form with escapes shows the exact path. */
const PATHS = {
  PATH: "@src/__init__.py",
  ESCAPED: "@src/\\_\\_init\\_\\_.py",
  BOLD: "@src/**init**.py",
};
/**
 * What can stand directly before the "@" of a path. Each row: the text, what the editor sends after the
 * user types it, and what it sends after the user opens it as a stored message and edits it.
 */
const BEFORE_PATH: ReadonlyArray<readonly [text: string, typed: string, stored: string]> = [
  ["PATH", "PATH", "PATH"],
  ["a PATH", "a PATH", "a PATH"],
  ["a\nPATH", "a\nPATH", "a\nPATH"],
  // A path right after code, a link or a format goes out as typed.
  ["`c`PATH", "`c`PATH", "`c`PATH"],
  ["`c)`PATH", "`c)`PATH", "`c)`PATH"],
  ["LINKPATH", "LINKPATH", "LINKPATH"],
  ["BAREPATH", "BAREPATH", "BAREPATH"],
  ["**b**PATH", "**b**PATH", "**b**PATH"],
  ["*i*PATH", "*i*PATH", "*i*PATH"],
  ["_i_ and ~~s~~PATH", "*i* and ~~s~~PATH", "*i* and ~~s~~PATH"],
  ["**PATH** ok", "**PATH** ok", "**PATH** ok"],
  ["*PATH* ok", "*PATH* ok", "*PATH* ok"],
  ["~~PATH~~ ok", "~~PATH~~ ok", "~~PATH~~ ok"],
  // The first "@" starts the mention.
  ["TAGPATH", "@GPT-6ESCAPED", "@GPT-6ESCAPED"],
  ["_PATH", "\\_ESCAPED", "\\_ESCAPED"],
  ["[PATH", "[ESCAPED", "[ESCAPED"],
  // The reader takes no mention after these signs, so only escapes keep a typed path.
  ["(PATH", "(ESCAPED", "(BOLD"],
  ["{PATH", "{ESCAPED", "{BOLD"],
  ["<PATH", "<ESCAPED", "<BOLD"],
  ['"PATH', '"ESCAPED', '"BOLD'],
  ["'PATH", "'ESCAPED", "'BOLD"],
  // An "@" in a word, a mail address or a URL is no mention, so the signs after it are a format.
  ["aPATH", "aBOLD", "aBOLD"],
  ["1PATH", "1BOLD", "1BOLD"],
  ["foo_PATH", "foo\\_BOLD", "foo\\_BOLD"],
  ["me@x.coPATH", "me@x.coBOLD", "me@x.coBOLD"],
  ["https://x.co/PATH", "https://x.co/BOLD", "https://x.co/BOLD"],
  ["https://x.co/?q=PATH", "https://x.co/?q=BOLD", "https://x.co/?q=BOLD"],
];
const draftOf = (row: string) =>
  row
    .replace("LINK", "[@a](https://x.co)")
    .replace("BARE", "<https://x.co>")
    .replace("TAG", "@GPT-6")
    .replace(/PATH|ESCAPED|BOLD/, (form) => PATHS[form as keyof typeof PATHS]);

void test("a text with a path opens as it was sent, and the next saves change nothing", async () => {
  type Saved = { sent: string; tags: ModelTag[]; doc: string; shown: string };
  const save = async (editor: Awaited<ReturnType<typeof mount>>): Promise<Saved> => {
    const { doc } = editor.view.state;
    const saved = { doc: String(doc), shown: doc.textContent };
    await editor.unmount();
    return { sent: editor.drafts.at(-1)!, tags: editor.sentTags.at(-1)!, ...saved };
  };
  /** Open a draft, type a character at its end and send it. */
  const edit = async (text: string, tags: ModelTag[], char: string) => {
    const editor = await mount(text, tags);
    const { doc } = editor.view.state;
    const end = TextSelection.atEnd(doc).from;
    await editor.select(end, end);
    await editor.type(char);
    return { opened: String(doc), ...(await save(editor)) };
  };
  for (const [row, typed, stored] of BEFORE_PATH) {
    const editor = await mount("");
    await typeRow(editor, row.replace("PATH", PATHS.PATH));
    const tags = row.includes("TAG") ? [{ ...tag, at: [[0, 6]] as Array<[number, number]> }] : [];
    for (const [way, first, expected] of [
      ["typed", await save(editor), draftOf(typed)],
      ["stored", await edit(draftOf(row), tags, "."), `${draftOf(stored)}.`],
    ] as const) {
      const about = `${way}: ${row}`;
      assert.equal(first.sent, expected, about);
      assert.equal(first.shown.includes(PATHS.PATH), !expected.includes(PATHS.BOLD), about);
      const second = await edit(first.sent, first.tags, "!");
      assert.equal(second.opened, first.doc, about);
      assert.equal(second.sent, `${expected}!`, about);
      const third = await edit(second.sent, second.tags, "?");
      assert.equal(third.opened, second.doc, about);
      assert.equal(third.sent, `${expected}!?`, about);
    }
  }
});

void test("the record of a model's text does not change where a mention starts", async () => {
  // Each row: the model's text, what the user types after it, and what goes out.
  for (const [marked, to] of [
    ["⟦me⟧", "⟦me⟧BOLD"],
    ["⟦https://x.co/⟧", "⟦https://x.co/⟧BOLD"],
    ["⟦go⟧ ", "⟦go⟧ PATH"],
  ] as const) {
    const [text, parts] = read(marked);
    const editor = await mount(text, [], parts);
    const end = TextSelection.atEnd(editor.view.state.doc).from;
    await editor.select(end, end);
    await editor.type(PATHS.PATH);
    const record = editor.records.at(-1);
    await editor.unmount();
    assert.equal(record, draftOf(to), marked);
  }
  // A link over the model's text and the user's own is one link.
  const [draft, places] = read("⟦go @src/⟧ now");
  const linked = await mount(draft, [], places);
  const link = schema.marks.link.create({ href: "https://x.co" });
  await React.act(async () => linked.view.dispatch(linked.view.state.tr.addMark(1, 13, link)));
  await linked.select(9, 9);
  await linked.type("__init__.py");
  const sent = linked.drafts.at(-1);
  await linked.unmount();
  assert.equal(sent, "[go @src/__init__.py now](https://x.co)");
  // Each row: a stored draft. Its places come back as they were, with the same formats.
  for (const row of ["⟦a⟧_PATH", "a_⟦@src/⟧__init__.py", "https:⟦//x.co/⟧PATH", "go ⟦PATH⟧ on", "go @src/__⟦init⟧__.py"]) {
    const [text, parts] = read(draftOf(row));
    const doc = parseMarkdown(text, [], parts);
    let model = "";
    doc.descendants((node) => {
      if (node.marks.some(({ type }) => type === schema.marks.model_part)) model += node.text;
    });
    assert.equal(model, text.slice(...parts[0]!), row);
  }
});

void test("a name gets a token only where the whole text has one", async () => {
  const paint = { slashLength: 0, mentions: true, skills: ["deploy"], models: [] };
  // Each row: the draft, and the names that show as tokens.
  for (const [marked, tokens] of [
    ["me@src ⟦x⟧", []],
    ["⟦me⟧@src", []],
    ["⟦x⟧$deploy", []],
    ["$deploy⟦s⟧", []],
    ["@sr⟦c⟧", []],
    ["⟦me⟧ @src $deploy", ["@src", "deploy"]],
  ] as const) {
    const [text, parts] = read(marked);
    const editor = await mount(text, [], parts, paint);
    const shown = [...editor.editor.querySelectorAll(".text-primary, .bg-primary\\/15.pe-0\\.5")];
    const names = shown.map((token) => token.textContent);
    await editor.unmount();
    assert.deepEqual(names, tokens, marked);
  }
});

void test("a path that the user types before code or in the text of a link stays as typed", async () => {
  for (const [before, after] of [
    ["go ", " then `c` end"],
    ["[go ", " on](https://x.co)"],
  ] as const) {
    const editor = await mount(before + after);
    await editor.select(4, 4);
    await editor.type(PATHS.PATH);
    const draft = editor.drafts.at(-1);
    await editor.unmount();
    assert.equal(draft, before + PATHS.PATH + after);
  }
});

void test("a pasted format that ends after a mention stays a format", async () => {
  const editor = await mount("");
  const text = "*see @src/__init__.py* and **ask @bob**, ok";
  const event = new dom.window.Event("paste", { bubbles: true, cancelable: true });
  Object.defineProperty(event, "clipboardData", {
    value: { getData: (type: string) => (type === "text/plain" ? text : ""), files: [] },
  });
  await React.act(async () => {
    editor.editor.dispatchEvent(event);
  });
  const draft = editor.drafts.at(-1);
  await editor.unmount();
  assert.equal(draft, text);
});

void test("a typed list marker starts a list, and an escaped star stays text", async () => {
  const list = await mount("");
  await list.type("- item");
  const html = list.editor.innerHTML;
  await list.unmount();
  assert.match(html, /<ul[^>]*><li[^>]*><p>item<\/p><\/li><\/ul>/);

  const escaped = await mount("");
  await escaped.type("\\*no*");
  const plain = escaped.editor.innerHTML;
  await escaped.unmount();
  assert.doesNotMatch(plain, /<em>/);
});

void test("Mod-b bolds the selection, and Shift-Enter adds a line break", async () => {
  const editor = await mount("hello world");
  await editor.select(1, 6);
  await editor.press("b", { [mod]: true });
  const bold = editor.drafts.at(-1);
  await editor.select(12, 12);
  await editor.press("Enter", { shiftKey: true });
  await editor.type("next");
  const draft = editor.drafts.at(-1);
  await editor.unmount();
  assert.equal(bold, "**hello** world");
  assert.equal(draft, "**hello** world\nnext");
});

void test("a selection shows the format toolbar with Bold pressed state", async () => {
  const editor = await mount("**bold** text");
  assert.equal(document.querySelector('[role="toolbar"]'), null);
  await editor.select(1, 5);
  const toolbar = document.querySelector('[role="toolbar"]');
  const bold = toolbar?.querySelector(`[aria-label="${msg("agent.format.bold")}"]`);
  const pressed = bold?.getAttribute("aria-pressed");
  await editor.unmount();
  assert.ok(toolbar, "the toolbar shows for a selection");
  assert.equal(toolbar?.getAttribute("aria-label"), msg("agent.format.toolbar"));
  assert.equal(pressed, "true");
});

void test("a draft that shows its source keeps each sign as typed and gets no format", async () => {
  const start = "# Title\n- **one**\n\n    `code` 5 * 3";
  const page = await mount(start, [], [], undefined, true);
  assert.equal(page.editor.querySelector("h1, ul, strong, code"), null);
  assert.equal(page.editor.querySelectorAll("br:not(.ProseMirror-trailingBreak)").length, 3);
  await page.type(" **bold** ");
  await page.press("b", { metaKey: true, ctrlKey: true });
  await page.press("Enter");
  await page.type("- x");
  assert.equal(page.drafts.at(-1), `${start} **bold** \n- x`);
  assert.equal(page.editor.querySelector("ul, strong"), null);
  await page.select(1, 6);
  assert.equal(document.querySelector("[role=toolbar]"), null);
  await page.unmount();
});

void test("a draft that shows its source keeps tagged models and the places of a model's text", async () => {
  const [text, parts] = read("ask ⟦$deploy now⟧ and\n@Opus 5.5 please");
  const at = text.indexOf("@Opus");
  const tag: ModelTag = { value: "opus", label: "Opus 5.5", at: [[at, at + 9]] };
  const page = await mount(text, [tag], parts, undefined, true);
  await page.type("!");
  assert.equal(page.records.at(-1), "ask ⟦$deploy now⟧ and\n@Opus 5.5 please!");
  assert.deepEqual(page.sentTags.at(-1), [tag]);
  await page.unmount();
});

void test("a paste into a draft that shows its source adds the text, not its format", async () => {
  const page = await mount("", [], [], undefined, true);
  const event = new dom.window.Event("paste", { bubbles: true, cancelable: true });
  const data: Record<string, string> = { "text/plain": "**a**\r\n- b", "text/html": "<b>a</b><ul><li>b</li></ul>" };
  Object.assign(event, { clipboardData: { getData: (type: string) => data[type] ?? "", files: [], items: [] } });
  await React.act(async () => {
    page.editor.dispatchEvent(event);
  });
  assert.equal(page.drafts.at(-1), "**a**\n- b");
  assert.equal(page.editor.querySelector("strong, ul"), null);
  await page.unmount();
});

void test("task lists keep their text, and a text that only looks like a task stays text", () => {
  for (const text of [
    "- [ ] one\n- [x] two **bold**\n- three",
    "- [ ] one\n  - [x] nested\n- [ ] two",
    "1. [x] first\n2. [ ] second",
    "- \\[ ] typed as text",
    "- [link](https://x.co)\n- [] a",
    "[ ] no list",
    "| a | b |\n| --- | --- |\n| 1 | 2 |",
  ])
    assert.equal(serializeMarkdown(parseDraft(text)), text);
  // A tag and a model's text use the other serializer.
  for (const text of ["- [x] ask @GPT-6 now", "- \\[ ] ask @GPT-6"]) {
    const at = text.indexOf("@");
    const tag: ModelTag = { value: "gpt-6", label: "GPT-6", at: [[at, at + 6]] };
    const doc = parseDraft(text, [tag]);
    assert.equal(doc.firstChild!.firstChild!.attrs.checked, text.includes("x") || null);
    assert.equal(serializeTagged(doc).text, text);
    assert.equal(serializeTagged(doc).tags.length, 1);
  }
});

void test("a typed task shows a checkbox, a click changes the draft, and Enter adds an open task", async () => {
  const box = await mount("");
  await box.type("- [x] one");
  assert.equal(box.drafts.at(-1), "- [x] one");
  await box.press("Enter");
  await box.type("two");
  assert.equal(box.drafts.at(-1), "- [x] one\n\n- [ ] two");
  const boxes = () => [...box.editor.querySelectorAll<HTMLInputElement>("li > input[type=checkbox]")];
  assert.deepEqual(boxes().map((input) => input.checked), [true, false]);
  assert.equal(boxes()[0]!.getAttribute("aria-label"), msg("agent.format.task_done"));
  await React.act(async () => boxes()[1]!.click());
  assert.equal(box.drafts.at(-1), "- [x] one\n\n- [x] two");
  await React.act(async () => boxes()[0]!.click());
  assert.equal(box.drafts.at(-1), "- [ ] one\n\n- [x] two");
  // Enter on an empty task leaves the list.
  await box.press("Enter");
  await box.press("Enter");
  await box.type("end");
  assert.equal(box.drafts.at(-1), "- [ ] one\n\n- [x] two\n\nend");
  await box.unmount();

  const plain = await mount("- one");
  assert.equal(plain.editor.querySelector("input"), null);
  await plain.unmount();
});
