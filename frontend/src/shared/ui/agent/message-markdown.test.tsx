/*
 * node --test cannot load .tsx, so this runs through jiti (message-markdown.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { setClientLocale } from "@/shared/lib/runtime-locale";
import { setServerMessages } from "@/shared/lib/runtime-messages";
import { Wrench } from "@/shared/ui/icons";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { MessageMarkdown } = await import("./message-markdown");
const { SkillsContext } = await import("./skill-names");
const { LiveToolText, ToolNamesContext } = await import("./tool-names");
const { UiActionsContext } = await import("./ui-block-view");
const REVIEW_SKILL = [{ name: "review", description: "Review the diff." }];

setServerMessages(buildActiveCatalog("en"), "en");
setClientLocale("en");

const render = (content: string, tone?: "user-message", streaming?: boolean) =>
  renderToStaticMarkup(<MessageMarkdown content={content} tone={tone} streaming={streaming} />);

/** Render `content` as an agent's reply bubble, which opts in to visualizations. */
const renderReply = (content: string, tone?: "user-message", streaming?: boolean) =>
  renderToStaticMarkup(
    <MessageMarkdown content={content} tone={tone} streaming={streaming} visualizations />,
  );

const count = (html: string, part: string) => html.split(part).length - 1;

/** The rendered message without its stylesheet, whose selectors name every feature. */
const body = (html: string) => html.replace(/<style[\s\S]*?<\/style>/g, "");

/** Render `content` as an agent answer in a chat that provides ui actions. */
const renderInChat = (
  content: string,
  opts: { tone?: "user-message"; streaming?: boolean; busy?: boolean } = {},
) =>
  renderToStaticMarkup(
    <UiActionsContext.Provider value={{ send: () => {}, busy: opts.busy ?? false }}>
      <MessageMarkdown content={content} tone={opts.tone} streaming={opts.streaming} uiBlocks />
    </UiActionsContext.Provider>,
  );

void describe("MessageMarkdown", () => {
  void it("ships its stylesheet once, before the message", () => {
    const html = render("text");
    assert.ok(html.startsWith("<style"), html);
    assert.ok(html.includes('data-href="skynet-message-markdown"'), html);
    assert.ok(html.includes(".md-root > :first-child"), "the CSS text is not escaped");
  });

  void it("keeps heading levels", () => {
    const html = render("# One\n\n## Two");
    assert.ok(html.includes("<h1") && html.includes("<h2"), html);
  });

  void it("gives a code block a language title, a wrap toggle and a copy button", () => {
    const html = render("```html\n<p>x</p>\n```\n\n```\nplain\n```");
    assert.ok(html.includes(">HTML</span>"), html);
    // As in ChatGPT, a fence with no tag is titled "Code".
    assert.ok(html.includes(">Code</span>"), html);
    assert.ok(html.includes('aria-label="Enable word wrap"'), html);
    assert.ok(html.includes('aria-pressed="false"'), html);
    assert.ok(html.includes('aria-label="Copy code"'), html);
  });

  void it("names a fence language as Codex does", () => {
    const html = render("```ts\nx\n```\n\n```zsh\nls\n```\n\n```text\nhi\n```\n\n```odd\nx\n```");
    assert.ok(html.includes(">TypeScript</span>"), html);
    assert.ok(html.includes(">Bash</span>"), html);
    // Shows the key itself until the catalog has shared.agent.plain_text.
    assert.ok(/>(Plain text|shared\.agent\.plain_text)<\/span>/.test(html), html);
    assert.ok(html.includes(">odd</span>"), html);
  });

  void it("hides the copy button of a fence that is still streaming", () => {
    assert.equal(count(render("```py\nx = 1", undefined, true), 'aria-label="Copy code"'), 0);
    const both = render("```py\na\n```\n\n```py\nb", undefined, true);
    assert.equal(count(both, 'aria-label="Copy code"'), 1, both);
    assert.equal(count(render("```py\nx = 1\n```", undefined, true), 'aria-label="Copy code"'), 1);
    assert.equal(count(render("```py\nx = 1"), 'aria-label="Copy code"'), 1);
  });

  void it("sizes table columns by their longest cell, as Codex does", () => {
    const long = "x".repeat(120);
    const html = render(`| n | text |\n|-|-|\n| 12 | ${long} |`);
    assert.ok(html.includes('<th data-col-size="sm">n</th>'), html);
    assert.ok(html.includes('<td data-col-size="sm" data-numeric="">12</td>'), html);
    assert.ok(html.includes('<td data-col-size="lg">'), html);
  });

  void it("styles code with the Settings code font and size variables", () => {
    const html = render("`a`");
    assert.ok(html.includes("font-family: var(--md-code-font, var(--font-mono))"), html);
    assert.ok(html.includes("font-size: var(--md-code-size, 0.875rem)"), html);
  });

  void it("loads inline images, gates remote ones behind a host click, and refuses the rest", () => {
    const html = render(
      "![in](data:image/png;base64,AAAA) ![remote](https://a.b/i.png?d=x) ![bad](http://a.b/i.png)",
    );
    assert.ok(/<img src="data:image\/png;base64,AAAA" alt="in"/.test(html), html);
    assert.ok(!html.includes('<img src="https://'), html);
    assert.ok(html.includes("Show image from a.b"), html);
    assert.ok(html.includes("Image unavailable"), html);
    assert.ok(!html.includes("http://a.b"), html);
  });

  void it("groups a paragraph of images into a grid and adds hex swatches", () => {
    const html = render(
      "![a](data:image/png;base64,AA) ![b](data:image/png;base64,BB)\n\nUse #1a2b3c and `#ffffff`.",
    );
    assert.ok(html.includes('class="md-image-grid"'), html);
    assert.equal(html.match(/data-hex-color-swatch/g)?.length, 2, html);
    assert.ok(html.includes("background-color:#1a2b3c"), html);
  });

  void it("does not nest a link for a linked remote image", () => {
    const html = render("[![i](https://a.b/i)](https://c.d)");
    assert.equal(html.match(/<a /g)?.length ?? 0, 1, html);
    assert.ok(!html.includes("https://a.b/i"), html);
  });

  void it("offers no remote image on a surface whose link check rejects it", () => {
    const html = renderToStaticMarkup(
      <MessageMarkdown content={"![chart](https://a.b/i.png)"} allowLink={() => false} />,
    );
    assert.ok(!html.includes("<button"), html);
    assert.ok(html.includes("<span>chart</span>"), html);
    const open = renderToStaticMarkup(<MessageMarkdown content={"![chart](https://a.b/i.png)"} />);
    assert.ok(open.includes('<button type="button" class="md-image-note"'), open);
  });

  void it("shows raw HTML as text but turns <br> into a line break", () => {
    const html = render("| a |\n|-|\n| 1<br>2 |\n\n<b>raw</b>");
    assert.ok(html.includes("<br/>"), html);
    assert.ok(html.includes("&lt;b&gt;raw&lt;/b&gt;"), html);
    assert.ok(html.includes('aria-label="Copy table"'), html);
  });

  void it("draws an svg fence as an image, never as inline markup", () => {
    const html = render('```svg\n<svg onload="x()"><circle r="1"/></svg>\n```');
    assert.ok(html.includes('<img src="data:image/svg+xml;charset=utf-8,%3Csvg'), html);
    assert.ok(!html.includes("<svg onload"), html);
    assert.ok(html.includes('aria-label="Show source"'), html);
    assert.ok(!html.includes('aria-label="Enable word wrap"'), html);
  });

  void it("draws an svg fence with a lone surrogate without a crash", () => {
    const html = render("```svg\n<svg>\ud83d</svg>\n```");
    assert.ok(html.includes('<img src="data:image/svg+xml;charset=utf-8,'), html);
  });

  void it("keeps a streaming svg fence as code until it closes", () => {
    const html = render("```svg\n<svg>", undefined, true);
    // The header's file icon is an image too; only the drawn svg counts.
    assert.ok(!html.includes('<img src="data:image/svg+xml;charset=utf-8'), html);
    assert.ok(html.includes("&lt;svg&gt;"), html);
  });

  void it("gives a latex fence a preview with a source toggle", () => {
    const html = render("```latex\nx^2\n```");
    assert.ok(html.includes(">LaTeX</span>"), html);
    assert.ok(html.includes('aria-label="Show source"'), html);
  });

  void it("titles an untagged fence Code, even when its language is guessed", () => {
    const json = render('```\n{"a": 1}\n```');
    assert.ok(!json.includes(">JSON</span>"), json);
    assert.ok(json.includes('truncate text-foreground/70">Code</span>'), json);
    assert.ok(!render("```\ndef f(x):\n    return x\n```").includes(">Python</span>"));
  });

  void it("shows a spinner first in the header of a fence that is still streaming", () => {
    const html = body(render("```py\nx = 1", undefined, true));
    const spinner = html.indexOf("animate-spin");
    assert.ok(spinner > 0, html);
    assert.ok(spinner < html.indexOf('aria-label="Enable word wrap"'), html);
    assert.ok(!body(render("```py\nx = 1\n```", undefined, true)).includes("animate-spin"));
  });

  void it("keeps a plain text fence unwrapped, with no wrap toggle", () => {
    const html = render("```txt\n+--+\n|  |\n+--+\n```");
    assert.ok(!html.includes("word wrap"), html);
    assert.ok(html.includes("whitespace-pre"), html);
  });

  void it("shows a streaming visualize fence as a note, not as code", () => {
    const html = renderReply('```visualize\n<div id="c"></div><script>', undefined, true);
    assert.ok(html.includes("Creating visualization"), html);
    assert.ok(!html.includes("&lt;div"), html);
    assert.ok(!html.includes("Copy code"), html);
  });

  void it("loads a closed visualize fence in a frame, not as code", () => {
    const html = renderReply('```visualize\n<div id="c"></div>\n```');
    assert.ok(html.includes("Loading visualization"), html);
    assert.ok(!html.includes("&lt;div"), html);
  });

  void it("shows a visualize fence as code where nothing opts in, as in tool output", () => {
    for (const streaming of [false, true]) {
      const page = body(render('```visualize\n<div id="c"></div>\n```', undefined, streaming));
      assert.ok(page.includes("&lt;div"), page);
      assert.ok(!page.includes("<iframe"), page);
      assert.ok(!page.includes("isualization"), page);
    }
  });

  void it("shows a visualize fence it cannot draw as code", () => {
    const page = body(renderReply("```visualize\n<html><body>x</body></html>\n```"));
    assert.ok(page.includes("&lt;html&gt;"), page);
    assert.ok(page.includes('aria-label="Copy code"'), page);
    assert.ok(!page.includes("visualization"), page);
  });

  void it("never draws a visualization in a user message", () => {
    const html = body(renderReply('```visualize\n<div id="c"></div>\n```', "user-message"));
    assert.ok(html.includes("&lt;div"), html);
    assert.ok(!html.includes("isualization"), html);
  });

  void it("renders a user message's code fence as a plain block", () => {
    const html = render("hi\n\n```js\nx\n```", "user-message");
    assert.ok(html.includes("md-user"), html);
    assert.ok(html.includes("bg-current/10"), html);
    assert.ok(!html.includes("Copy code"), html);
  });

  void it("shows a sent installed skill as a token, like the composer", () => {
    const html = renderToStaticMarkup(
      <SkillsContext.Provider value={REVIEW_SKILL}>
        <MessageMarkdown
          content={"use $review and $other, not `$review` or US$review"}
          tone="user-message"
        />
      </SkillsContext.Provider>,
    );
    assert.equal(count(html, "data-skill-token"), 1, html);
    // The hover card finds the token by this name.
    assert.equal(count(html, 'data-skill-name="review"'), 1, html);
    assert.ok(html.includes('<span class="text-[length:0px]">$</span>review'), html);
    assert.ok(html.includes("$other"), html);
    assert.ok(html.includes("<code") && html.includes("$review</code>"), html);
  });

  void it("shows a sent model tag as a token with its effort, like a sent skill", () => {
    const html = renderToStaticMarkup(
      <MessageMarkdown
        content={"ask @Opus 5.5\u00a0High and @GPT-6, not `@GPT-6` or @GPT-6x"}
        tone="user-message"
        modelTags={[
          {
            value: "claude-code/opus",
            label: "Opus 5.5 · Claude Code",
            effort: "high",
            at: [[4, 18]],
          },
          { value: "codex-cli/gpt", label: "GPT-6 · Codex", at: [[23, 29]] },
        ]}
      />,
    );
    assert.equal(count(html, 'data-model-tag=""'), 2, html);
    // The hover card finds the token by its model and effort.
    assert.equal(count(html, 'data-skill-name="model:claude-code/opus:high"'), 1, html);
    assert.equal(count(html, 'data-skill-name="model:codex-cli/gpt:"'), 1, html);
    assert.ok(html.includes('<span class="text-[length:0px]">@</span>Opus 5.5<span'), html);
    assert.ok(html.includes("\u00a0High</span>"), html);
    assert.ok(html.includes("@GPT-6</code>") && html.includes("@GPT-6x"), html);
  });

  void it("leaves a typed model name as text when the message stores no tag", () => {
    assert.equal(count(render("ask @GPT-6", "user-message"), "data-model-tag"), 0);
  });

  // The backend test reads the same cases: a name shows as a token exactly when its skill loads.
  void it("shows a token for each skill that the backend loads, and no other", () => {
    const { names, cases } = JSON.parse(
      readFileSync(
        join(
          import.meta.dirname,
          "../../../../../backend/core/service_gateway/tests/skill_mention_cases.json",
        ),
        "utf8",
      ),
    ) as { names: string[]; cases: Array<{ message: string; found: string[] }> };
    const skills = names.map((name) => ({ name, description: "" }));
    for (const { message, found } of cases) {
      const html = renderToStaticMarkup(
        <SkillsContext.Provider value={skills}>
          <MessageMarkdown content={message} tone="user-message" />
        </SkillsContext.Provider>,
      );
      const shown = [...html.matchAll(/data-skill-name="([^"]*)"/g)].map((m) => m[1]);
      assert.deepEqual([...new Set(shown)], found, message);
    }
  });

  // The composer shows no token for these, so the shared cases do not hold them.
  void it("shows a token for a skill behind an HTML entity or a table pipe", () => {
    for (const content of ["&#36;review", "| a | b |\n| - | - |\n| `x|$review` |"]) {
      const html = renderToStaticMarkup(
        <SkillsContext.Provider value={REVIEW_SKILL}>
          <MessageMarkdown content={content} tone="user-message" />
        </SkillsContext.Provider>,
      );
      assert.equal(count(html, 'data-skill-name="review"'), 1, html);
    }
  });

  void it("leaves skill mentions as text in an agent reply", () => {
    const html = renderToStaticMarkup(
      <SkillsContext.Provider value={REVIEW_SKILL}>
        <MessageMarkdown content="use $review" />
      </SkillsContext.Provider>,
    );
    assert.equal(count(html, "data-skill-token"), 0, html);
  });

  void describe("tool names", () => {
    const lookup = (name: string, marked: boolean) =>
      name === "read_file" || name === "exec_command" || (marked && name === "subagent")
        ? { title: `<${name.replace("_", " ")}>`, icon: Wrench }
        : null;
    const tools = (content: string, props: Partial<React.ComponentProps<typeof MessageMarkdown>> = {}) => {
      const html = renderToStaticMarkup(
        <ToolNamesContext.Provider value={lookup}>
          <MessageMarkdown content={content} toolNames {...props} />
        </ToolNamesContext.Provider>,
      );
      return [...html.matchAll(/data-tool-name="(\w+)"/g)].map((m) => m[1]);
    };

    void it("draws a named tool, plain or as code", () => {
      assert.deepEqual(tools("I call read_file, then `exec_command`."), ["read_file", "exec_command"]);
      assert.deepEqual(tools("**read_file** (exec_command)\n\n- `subagent`"), ["read_file", "exec_command", "subagent"]);
      assert.deepEqual(tools("Then I use read_file."), ["read_file"]);
      // Hebrew prefixes: a letter with a hyphen, and one written onto the name.
      const bet = String.fromCharCode(0x5d1);
      assert.deepEqual(tools(`${bet}-read_file, ${bet}exec_command.`), ["read_file", "exec_command"]);
    });

    void it("keeps the original name for a copy and shows the title", () => {
      const html = renderToStaticMarkup(
        <ToolNamesContext.Provider value={lookup}>
          <MessageMarkdown content="Use read_file" toolNames />
        </ToolNamesContext.Provider>,
      );
      assert.ok(/select-none">&lt;read file&gt;<\/bdi><span[^>]*text-\[length:0px\][^>]*>read_file</.test(html), html);
    });

    void it("leaves words, code, paths, links and longer names as text", () => {
      for (const text of [
        "a subagent helps",
        "```py\nread_file\n```",
        "`read_file(path)`",
        "read_file(path)",
        "src/read_file and read_file/x and read_file.py and ./read_file",
        "https://example.com/read_file",
        "[read_file](https://example.com)",
        "my_read_file read_files pre-read_file read_file-old --read_file $read_file",
        "foo.read_file read_file=1",
      ])
        assert.deepEqual(tools(text), [], text);
    });

    void it("waits for the end of a word that still streams", () => {
      assert.deepEqual(tools("I call read_file", { streaming: true }), []);
      assert.deepEqual(tools("I call read_file ", { streaming: true }).length <= 1, true);
      assert.deepEqual(tools("I call read_file now", { streaming: true }), ["read_file"]);
      assert.deepEqual(tools("I call read_file"), ["read_file"]);
    });

    void it("changes nothing in a user message or where nothing opts in", () => {
      assert.deepEqual(tools("read_file `read_file`", { tone: "user-message" }), []);
      assert.deepEqual(tools("read_file `read_file`", { toolNames: false }), []);
    });

    void it("draws names in the live thinking line without its ticks", () => {
      const live = (text: string) =>
        renderToStaticMarkup(
          <ToolNamesContext.Provider value={lookup}>
            <LiveToolText text={text} />
          </ToolNamesContext.Provider>,
        );
      const html = live("Run `subagent` with read_file on `a.py`, then `exec");
      assert.deepEqual([...html.matchAll(/data-tool-name="(\w+)"/g)].map((m) => m[1]), ["subagent", "read_file"]);
      assert.ok(html.endsWith(" on a.py, then exec"), html);
      assert.equal(count(live("a subagent and read_file"), "data-tool-name"), 0);
    });
  });

  void it("strikes through only a double tilde, as Claude and Codex do", () => {
    const html = render("a ~one~ b ~~two~~");
    assert.equal(count(html, "<del>"), 1, html);
    assert.ok(html.includes("~one~") && html.includes("<del>two</del>"), html);
  });

  void it("keeps a footnote link in the same tab and an outside link in a new one", () => {
    const html = render("Text[^1] and [site](https://example.com)\n\n[^1]: Note.");
    assert.ok(html.includes('class="footnotes"'), html);
    const footnoteLink = /<a [^>]*href="#(user-content-[\w-]*fn-1)"[^>]*>/.exec(html);
    assert.ok(footnoteLink && !footnoteLink[0].includes("target="), html);
    assert.ok(html.includes(`id="${footnoteLink[1]}"`), html);
    assert.ok(/<a [^>]*href="https:\/\/example.com"[^>]*target="_blank"/.test(html), html);
  });

  void it("gives each message its own footnote ids", () => {
    const note = "Text[^1]\n\n[^1]: Note.";
    const html = renderToStaticMarkup(
      <>
        <MessageMarkdown content={note} />
        <MessageMarkdown content={note} />
      </>,
    );
    const ids = [...html.matchAll(/href="#(user-content-[\w-]*fn-1)"/g)].map((m) => m[1]);
    assert.equal(ids.length, 2, html);
    assert.notEqual(ids[0], ids[1], html);
  });

  void it("gives a closed mermaid fence a diagram view with its source one click away", () => {
    const html = render("```mermaid\ngraph TD; A-->B\n```");
    assert.ok(html.includes(">Mermaid</span>"), html);
    assert.ok(html.includes('aria-label="Show source"'), html);
  });

  void it("shows a streaming mermaid fence as code until it closes", () => {
    const html = render("```mermaid\ngraph TD; A-->", undefined, true);
    assert.ok(!html.includes('aria-label="Show source"'), html);
    assert.ok(html.includes("graph TD; A--&gt;"), html);
  });

  void it("draws a ui fence as components only in a chat that provides ui actions", () => {
    const block = '```ui\n<row><stat label="Score" value="0.82"/></row>\n```';
    const drawn = renderInChat(block);
    assert.ok(drawn.includes(">Score</div>") && drawn.includes(">0.82</div>"), drawn);
    assert.ok(!drawn.includes("&lt;stat"), drawn);
    const plain = render(block);
    assert.ok(plain.includes("&lt;stat"), plain);
    // As on the share page: the answer asks for ui blocks, but no chat provides actions.
    const shared = renderToStaticMarkup(<MessageMarkdown content={block} uiBlocks />);
    assert.ok(shared.includes("&lt;stat"), shared);
    const user = renderInChat(block, { tone: "user-message" });
    assert.ok(user.includes("&lt;stat"), user);
  });

  void it("draws a streaming ui fence as it grows, without its half-typed tag", () => {
    const html = renderInChat('```ui\n<row><stat label="A" value="1"/><stat lab', {
      streaming: true,
    });
    // The stylesheet comes first, so only the message after it is checked.
    const message = html.slice(html.indexOf("</style>"));
    assert.ok(message.includes(">A</div>"), message);
    assert.ok(!message.includes("lab"), message);
  });

  void it("shows hostile markup in a ui fence as text", () => {
    const html = renderInChat(
      '```ui\n<script>alert(1)</script><form><input label=a /><button send="x" onclick="alert(1)">Go</button></form>\n```',
    );
    assert.ok(!html.includes("<script"), html);
    assert.ok(html.includes("&lt;script&gt;alert(1)&lt;/script&gt;"), html);
    assert.ok(!html.includes("onclick"), html);
    assert.ok(html.includes(">Go</button>"), html);
  });

  void it("turns a ui block's send buttons off while a reply streams", () => {
    const block = "```ui\n<form><input label=a /><button>Next</button></form>\n```";
    const button = (html: string) => html.slice(html.lastIndexOf("<button"));
    assert.ok(!button(renderInChat(block)).includes('disabled=""'), renderInChat(block));
    const busy = button(renderInChat(block, { busy: true }));
    assert.ok(busy.includes('disabled=""') && busy.includes(">Next</button>"), busy);
  });

  void it("draws a ui block as valid DOM, whatever the nesting", () => {
    const html = renderInChat(
      "```ui\n<text>See <list><item>one</item></list><table><tr><td>a</td></tr></table></text>" +
        "<td>stray cell</td><tr><th>stray row</th></tr><item>stray item</item>" +
        "<badge><row>in badge</row></badge>\n```",
    );
    const block = html.slice(html.indexOf("</style>") + 1);
    assert.ok(!/<p[ >]/.test(block), html);
    assert.equal((block.match(/<td/g) ?? []).length, 1, html);
    assert.equal((block.match(/<th/g) ?? []).length, 0, html);
    assert.equal((block.match(/<tr/g) ?? []).length, 1, html);
    assert.equal((block.match(/<li/g) ?? []).length, 1, html);
    for (const text of ["stray cell", "stray row", "stray item", "in badge"])
      assert.ok(block.includes(text), text);
    const badge = block.slice(block.indexOf('data-slot="badge"'));
    assert.ok(badge.indexOf("in badge") < badge.indexOf("<"), badge);
  });

  void it("lets each ui block part find its own direction, as Markdown paragraphs do", () => {
    // "Shalom": Hebrew after an English stat, so the block's first strong letter is Latin.
    const hebrew = `\u05e9\u05dc\u05d5\u05dd`;
    const html = renderInChat(
      `\`\`\`ui\n<stat label="Score" value="0.82"/><text>${hebrew}</text>` +
        `<table><tr><th>${hebrew}</th><td>${hebrew}</td></tr></table>` +
        `<list><item>${hebrew}</item></list>\n\`\`\``,
    );
    const block = html.slice(html.indexOf("</style>"));
    assert.ok(
      block.includes(
        `<div dir="auto" class="whitespace-pre-wrap"><span class="whitespace-pre-wrap">${hebrew}`,
      ),
      block,
    );
    assert.ok(block.includes('dir="auto" class="text-lg font-semibold tabular-nums">0.82'), block);
    assert.ok(block.includes('<th dir="auto" scope="row">') && block.includes('<td dir="auto">'), block);
    assert.ok(block.includes('<ul dir="auto"'), block);
  });

  void it("lets ui labels, badges and buttons find their direction and wrap a long label", () => {
    const html = renderInChat(
      '```ui\n<stat label="Score" value="0.82" delta="+0.05"/><progress label="Done" value="3"/>' +
        "<badge>best</badge><form><input label=a /><button>Compare them</button></form><button copy>0.82</button>\n```",
    );
    const block = html.slice(html.indexOf("</style>"));
    assert.ok(block.includes('<div dir="auto" class="text-xs text-muted-foreground">Score'), block);
    assert.ok(
      block.includes('<div dir="auto" class="text-xs text-muted-foreground tabular-nums">+0.05'),
      block,
    );
    assert.match(block, /<span[^>]*dir="auto"[^>]*>Done<\/span>/);
    // jsdom and the server have no layout, so the wrap classes stand in for a wrapped label.
    const badge = block.match(/<span[^>]*data-slot="badge"[^>]*>/)?.[0] ?? "";
    assert.ok(badge.includes('dir="auto"'), badge);
    for (const cls of ["max-w-full", "whitespace-normal", "break-words"])
      assert.ok(badge.includes(cls), badge);
    assert.ok(!badge.includes("whitespace-nowrap"), badge);
    const buttons = block.match(/<button[^>]*>/g) ?? [];
    assert.equal(buttons.length, 2, block);
    for (const button of buttons) {
      assert.ok(button.includes('dir="auto"'), button);
      for (const cls of [
        "h-auto",
        "min-h-8",
        "py-1.5",
        "max-w-full",
        "whitespace-normal",
        "break-words",
        "text-start",
      ])
        assert.ok(button.includes(cls), button);
      assert.ok(!button.includes("whitespace-nowrap") && !button.includes(" h-8 "), button);
    }
  });

  void it("keeps a ui button off after the reply ends when the source never closed it", () => {
    const closed = renderInChat("```ui\n<button copy>Delete the draft</button>\n```");
    const button = (html: string) => html.slice(html.lastIndexOf("<button"));
    assert.ok(!button(closed).includes('disabled=""'), closed);
    for (const cut of ["```ui\n<form><input label=a /><button>Delete the", "```ui\n<button copy>rm -rf /tmp/a"]) {
      const html = renderInChat(cut);
      assert.ok(button(html).includes('disabled=""'), html);
    }
  });
});
