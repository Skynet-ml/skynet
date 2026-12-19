/*
 * Server render of each ui element. ui-block-view.render.test.ts spawns it through jiti
 * inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { setClientLocale } from "@/shared/lib/runtime-locale";
import { setServerMessages } from "@/shared/lib/runtime-messages";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { UiActionsContext, UiBlock } = await import("./ui-block-view");

setServerMessages(buildActiveCatalog("en"), "en");
setClientLocale("en");

type Host = React.ComponentProps<typeof UiBlock>["host"];

const render = (source: string, opts: { open?: boolean; busy?: boolean; host?: Host } = {}) =>
  renderToStaticMarkup(
    <UiActionsContext.Provider value={{ send: () => {}, busy: opts.busy ?? false }}>
      <UiBlock source={source} open={opts.open ?? false} host={opts.host} />
    </UiActionsContext.Provider>,
  );

void describe("UiBlock layout", () => {
  void it("draws a card with its default padding, radius and border", () => {
    const html = render("<card><title>Plan</title><text>Body</text></card>");
    assert.match(html, /class="[^"]*flex-col border border-border bg-card rounded-lg"/);
    assert.match(html, /style="gap:0.75rem;padding:1rem"/);
    assert.match(html, /role="heading" aria-level="3"[^>]*><span[^>]*>Plan</);
  });

  void it("draws rows as wrapping flex rows and boxes in either direction", () => {
    assert.match(render("<row>a</row>"), /flex-row flex-wrap/);
    assert.match(render('<box direction="row">a</box>'), /flex-row/);
    assert.match(render("<box>a</box>"), /flex-col/);
  });

  void it("draws a grid with clamped columns and spans", () => {
    const html = render("<grid columns={40}><grid-item span={2}>a</grid-item></grid>");
    assert.match(html, /grid-template-columns:repeat\(12, minmax\(0, 1fr\)\)/);
    assert.match(html, /grid-column:span 2 \/ span 2/);
  });

  void it("drops a size that could inject CSS", () => {
    const html = render('<box width="1px;background:url(x)" maxWidth={320}>a</box>');
    assert.doesNotMatch(html, /url\(x\)/);
    assert.match(html, /max-width:320px/);
  });

  void it("draws spacers, dividers and the old stack", () => {
    const html = render("<stack>a<spacer/><divider/></stack>");
    assert.match(html, /flex:1 1 0%/);
    assert.match(html, /<hr/);
  });

  void it("lets RTL text set its own direction", () => {
    // The lint bars Hebrew literals in source, so the RTL text comes from code points.
    const html = render(
      `<card><text>${String.fromCodePoint(0x5e9, 0x5dc, 0x5d5, 0x5dd)}</text></card>`,
    );
    assert.ok(html.split('dir="auto"').length >= 2);
  });

  void it("names a labeled container as a group", () => {
    assert.match(render('<row ariaLabel="Scores">a</row>'), /role="group" aria-label="Scores"/);
  });

  void it("draws no scroll box too low to show its content", () => {
    const html = render('<box scrollable height="0px" maxHeight={10}><input label="x"/></box>');
    assert.doesNotMatch(html, /height:/);
  });

  void it("keeps the natural size of a box that holds a control", () => {
    const html = render(
      '<col height="64px" width="300px" flex={1} scrollable><card maxHeight="200px"><button copy>Go</button></card></col><card height="300px">text</card>',
    );
    assert.doesNotMatch(html, /overflow-auto|flex:|width:300px|max-height/);
    assert.match(html, /height:min\(300px, 80vh\)/);
  });

  void it("drops the size of every box beside a control", () => {
    const html = render(
      '<form><col width="99999px" minWidth="5000px">x</col><row justify="end"><input label="Note"/></row></form>',
    );
    assert.doesNotMatch(html, /width:/);
  });

  void it("keeps spacing small beside a control and draws no empty filler there", () => {
    const html = render(
      '<form padding={16} gap={16}><card padding={16}><text>a</text></card><spacer minSize={16}/><col gap={2}/><text> \u2800 </text><divider/><input label="b"/></form>',
    );
    assert.match(html, /style="gap:1rem;padding:1rem"/);
    assert.equal(html.split("padding:").length - 1, 1);
    assert.doesNotMatch(html, /aria-hidden|gap:0.5rem|\u2800/);
    assert.equal(html.split("<hr").length - 1, 1);
    assert.match(render("<col><spacer minSize={4}/><text>a</text></col>"), /aria-hidden/);
  });

  void it("keeps content beside a control that only a child element shows", () => {
    const html = render(
      '<card><row><stat label="Score" value={0.82}/></row><button copy>Compare</button></card>',
    );
    assert.match(html, /Score/);
    const form = render(
      '<form><row><progress label="Done" value={40}/></row><col><divider/></col><text><link href="https://example.com"/></text><input label="A"/></form>',
    );
    assert.match(form, /Done/);
    assert.match(form, /<hr/);
    assert.match(form, /<a /);
  });

  void it("keeps an empty table cell beside a control, so the columns stay in line", () => {
    const html = render(
      '<form><table><tr><td>A</td><td></td><td>0.9</td></tr></table><select options={["x"]}/></form>',
    );
    assert.equal(html.split("<td").length - 1, 3);
  });

  void it("draws no choice with no shown option, and keeps a bare link beside a control", () => {
    const html = render(
      '<form><radio-group/><segmented-control options={[" ", {}]}/><select options={[]}/><link href="https://example.com/a"/><input label="x"/></form>',
    );
    assert.doesNotMatch(html, /fieldset|role="group"|<select/);
    assert.match(html, /<a [^>]*>https:\/\/example.com\/a</);
  });

  void it("draws markdown and math beside a control as text, and clips them elsewhere", () => {
    const host = {
      renderMarkdown: (text: string) => <b>{text}</b>,
      renderMath: (tex: string) => <i>{tex}</i>,
    };
    const inZone = render(
      "<row><button copy>Go</button><markdown>**m**</markdown><math>x</math></row>",
      {
        host,
      },
    );
    assert.doesNotMatch(inZone, /<b>|<i>/);
    const alone = render("<markdown>m</markdown><math>x</math>", { host });
    assert.match(alone, /class="min-w-0 overflow-hidden"><b>m<\/b>/);
    assert.match(alone, /class="min-w-0 overflow-hidden"><i>x<\/i>/);
  });

  void it("draws a field label that holds only spaces as no label", () => {
    const html = render('<input label="   "/>');
    assert.doesNotMatch(html, /<label/);
    assert.match(html, /aria-label="Field"/);
  });

  void it("clips a box with a size, so its content cannot spill over the box before", () => {
    assert.match(render('<box height="64px" justify="end">x</box>'), /overflow-clip/);
    assert.match(render("<box aspectRatio={2}>x</box>"), /overflow-clip/);
    assert.doesNotMatch(render("<box>x</box>"), /overflow-clip/);
    assert.doesNotMatch(render('<box height="64px" scrollable>x</box>'), /overflow-clip/);
  });

  void it("gives a full card in a control zone no width and no clip", () => {
    for (const source of [
      '<card size="full" width={300}><form><input label="a"/><button>Go</button></form></card>',
      '<form><card size="full"><input label="a"/></card><button>Go</button></form>',
    ]) {
      const html = render(source);
      assert.doesNotMatch(html, /width:/, source);
      assert.doesNotMatch(html, /overflow-clip/, source);
    }
    assert.match(render('<card size="full">x</card>'), /width:100%/);
  });

  void it("sets the block direction from its first letter", () => {
    const hebrew = String.fromCodePoint(0x5e9, 0x5dc, 0x5d7);
    assert.match(render(`<form><checkbox label="${hebrew}"/></form>`), /^<div dir="rtl"/);
    assert.match(render(`<code>x</code><text>1 ${hebrew}</text>`), /^<div dir="rtl"/);
    assert.match(render(`<text>Hi ${hebrew}</text>`), /^<div dir="ltr"/);
    assert.match(render("<divider/>"), /^<div class=/);
  });

  void it("draws a link with a control or a block inside as plain text", () => {
    for (const inner of [
      "<button copy>Go</button>",
      '<input label="a"/>',
      "<markdown>x</markdown>",
    ])
      assert.doesNotMatch(render(`<link href="https://example.com">${inner}</link>`), /<a /, inner);
    assert.match(render('<link href="https://example.com"><bold>x</bold></link>'), /<a /);
  });

  void it("draws a table with a control as wrapping lines, never a scroll box", () => {
    const html = render(
      '<table><tr><th>k</th><td><input label="a"/></td></tr></table><table><tr><td>x</td></tr></table>',
    );
    assert.equal(html.split("<table").length - 1, 1);
    // One for the block root, one for the plain table: the table with a control gets none.
    assert.equal(html.split("overflow-x-auto").length - 1, 2);
    assert.match(html, /flex-row flex-wrap/);
  });

  void it("keeps only the outer indent of nested quotes and lists that hold a control", () => {
    const quotes = render(
      `<form>${"<blockquote>".repeat(5)}<input label="a"/>${"</blockquote>".repeat(5)}</form>`,
    );
    assert.equal(quotes.split("ps-3").length - 1, 1);
    assert.equal(quotes.split("ps-0").length - 1, 4);
    assert.equal(quotes.split("before:hidden").length - 1, 5);
    const lists = render(
      '<form><list><li><list><li><input label="a"/></li></list></li></list><list><li>x</li></list></form>',
    );
    assert.equal(lists.split("list-inside ps-0").length - 1, 1);
    const stats = render(
      `<form>${"<stat>".repeat(4)}<input label="a"/>${"</stat>".repeat(4)}</form>`,
    );
    // One for the outer stat, one for the input box itself.
    assert.equal(stats.split("px-3").length - 1, 2);
    assert.equal(
      render(`${"<blockquote>".repeat(3)}x${"</blockquote>".repeat(3)}`).split("ps-3").length - 1,
      3,
    );
  });

  void it("draws a grid that holds a control as wrapping cells", () => {
    const html = render(
      '<grid columns={3}><grid-item span={2}><input label="a"/></grid-item><grid-item span={3}>b</grid-item></grid>',
    );
    assert.doesNotMatch(html, /grid-template-columns|grid-column/);
    assert.match(html, /flex-row \*:grow \*:basis-40[^"]*flex-wrap/);
  });
});

void describe("UiBlock text", () => {
  void it("draws inline marks", () => {
    const html = render("<text><b>a</b><em>b</em><u>c</u><del>d</del></text>").replace(
      /<\/?span[^>]*>/g,
      "",
    );
    assert.match(html, /<strong[^>]*>a<\/strong><em>b<\/em><u>c<\/u><s>d<\/s>/);
  });

  void it("styles text with color, size and a line clamp", () => {
    const html = render('<text color="danger" size="lg" maxLines={2}>x</text>');
    assert.match(html, /text-destructive text-base/);
    assert.match(html, /-webkit-line-clamp:2/);
    assert.match(render('<text maxLines="2">x</text>'), /-webkit-line-clamp:2/);
  });

  void it("clamps no text that holds a control", () => {
    assert.doesNotMatch(render('<text maxLines={1}>a<input label="x"/></text>'), /line-clamp/);
  });

  void it("draws a known color only", () => {
    assert.doesNotMatch(render('<badge color="constructor">x</badge>'), /function|undefined/);
    assert.match(render('<button copy variant="toString">x</button>'), /border/);
  });

  void it("keeps a nested link as text", () => {
    const html = render(
      '<link href="https://a.example/"><link href="https://b.example/">in</link></link>',
    );
    assert.equal(html.split("<a ").length - 1, 1);
  });

  void it("draws code inline, or as a block when it holds a newline", () => {
    assert.match(
      render("<code><b>x</b></code>"),
      /<code dir="ltr"[^>]*>&lt;b&gt;x&lt;\/b&gt;<\/code>/,
    );
    assert.match(render("<code>\na\nb\n</code>"), /<pre dir="ltr"[^>]*>a\nb<\/pre>/);
  });

  void it("draws escape content as text, never as tags", () => {
    assert.match(render("<escape><button>x</button></escape>"), /&lt;button&gt;x&lt;\/button&gt;/);
  });

  void it("hands markdown and math to the host, else shows the source", () => {
    const host: Host = {
      renderMarkdown: (text) => <i data-md>{text}</i>,
      renderMath: (tex) => <i data-tex>{tex}</i>,
    };
    assert.match(
      render("<markdown>**a**</markdown>", { host }),
      /<i data-md="true">\*\*a\*\*<\/i>/,
    );
    assert.match(render("<math>x^2</math>", { host }), /<i data-tex="true">x\^2<\/i>/);
    assert.match(render("<markdown>**a**</markdown>"), /whitespace-pre-wrap">\*\*a\*\*</);
    assert.match(render("<math>x^2</math>"), /<code dir="ltr">x\^2<\/code>/);
    assert.match(render("<math>x^", { host, open: true }), /<code dir="ltr">x\^<\/code>/);
  });

  void it("draws lists, tables, badges and stats", () => {
    const html = render(
      '<list ordered><li>one</li></list><table><tr><th>h</th></tr><tr><td>c</td></tr></table><badge tone="success">ok</badge><stat label="Score" value={0.82} delta="+3%"/>',
    );
    const bare = html
      .replace(/<\/?span class="whitespace-pre-wrap">/g, "")
      .replace(/<\/span>/g, "");
    assert.match(bare, /<ol dir="auto"[^>]*><li>one<\/li><\/ol>/);
    assert.match(
      bare,
      /<tbody><tr><th dir="auto" scope="col">h<\/th><\/tr><tr><td dir="auto">c<\/td><\/tr><\/tbody>/,
    );
    assert.match(html, /text-\[var\(--success\)\]" dir="auto">ok</);
    assert.match(html, /tabular-nums">0.82</);
  });

  void it("makes a th in a row with td cells a row header", () => {
    const html = render("<table><tr><th>k</th><td>v</td></tr></table>");
    assert.match(html, /<th dir="auto" scope="row">/);
  });

  void it("names each control that has no label", () => {
    const html = render(
      '<input/><textarea/><select options={["a"]}/><slider/><checkbox/><radio-group options={["a"]}/>',
    );
    assert.equal(html.split('aria-label="Field"').length - 1, 6);
    assert.doesNotMatch(render('<input label="Name"/>'), /aria-label/);
  });

  void it("shows every field after a control tag that has no close", () => {
    const html = render(
      '<form><input label="Name"><input label="Email"><hr><text>After</text></form>',
    );
    assert.match(html, />Name<.*>Email<.*<hr.*After/s);
  });

  void it("shows a slider default on the step that the form sends", () => {
    const html = render(
      "<slider min={0} max={10} step={3} defaultValue={10}/><slider min={0} max={1} step={0.1} defaultValue={0.33}/>",
    );
    assert.match(html, /value="9"[^>]*\/><output[^>]*>9<\/output>/);
    assert.match(html, /value="0.3"[^>]*\/><output[^>]*>0.3<\/output>/);
    assert.match(
      render("<slider min={0} max={0.6} step={0.0000001} defaultValue={0.6}/>"),
      /value="0.6"[^>]*\/><output[^>]*>0.6<\/output>/,
    );
    assert.match(
      render("<slider min={0} max={1} step={0.00000000003} defaultValue={0.5}/>"),
      /value="0.50000000001"[^>]*\/><output[^>]*>0.50000000001<\/output>/,
    );
    for (const [max, step] of [
      [0.7, 0.1],
      [0.3, 0.1],
      [2.3, 0.1],
    ]) {
      assert.match(
        render(`<slider min={0} max={${max}} step={${step}} defaultValue={${max}}/>`),
        new RegExp(`value="${max}"[^>]*/><output[^>]*>${max}</output>`),
      );
    }
  });

  void it("gives a textarea a row for each line of its default", () => {
    assert.match(render('<textarea defaultValue={"a\\nb\\nc\\nd\\ne"}/>'), /rows="5"/);
  });

  void it("drops the blank lines that could push a textarea default out of view", () => {
    const html = render('<textarea label="Notes" defaultValue={"\\n\\n ok\\n\\n\\n\\nhidden"}/>');
    assert.match(html, /> ok\nhidden<\/textarea>/);
  });

  void it("draws a row or item outside its table or list as its content only", () => {
    const html = render("<tr><td>x</td></tr><li>y</li>");
    assert.doesNotMatch(html, /<tr|<td|<li/);
    assert.match(html, /x.*y/);
  });

  void it("draws a loading line as a status with a named spinner", () => {
    assert.match(render("<loading/>"), /role="status".*Loading/);
    assert.match(render('<loading label="Fetching"/>'), /role="status".*Fetching/);
  });
});

void describe("UiBlock links", () => {
  void it("opens http links in a new tab without a referrer", () => {
    const html = render('<link href="https://example.com/a">Docs</link>');
    assert.match(
      html,
      /<a href="https:\/\/example.com\/a" target="_blank" rel="noreferrer noopener"[^>]*><span[^>]*>Docs<\/span><\/a>/,
    );
  });

  void it("draws other schemes, relative hrefs and hrefs the host refuses as text", () => {
    for (const href of ["javascript:alert(1)", "data:text/html,x", "/settings", "mailto:a@b"])
      assert.doesNotMatch(render(`<link href="${href}">x</link>`), /<a /, href);
    const host: Host = { allowLink: (href) => href.startsWith("https://docs.") };
    assert.doesNotMatch(render('<link href="https://evil.example">x</link>', { host }), /<a /);
    assert.match(render('<link href="https://docs.example">x</link>', { host }), /<a /);
  });
});

void describe("UiBlock controls", () => {
  void it("draws labeled fields with their defaults", () => {
    const html = render(
      '<input label="Name" defaultValue="Ada"/><textarea label="Notes" rows={50}/><checkbox label="Agree" defaultValue/><slider label="Level" min={1} max={5} defaultValue={9}/>',
    );
    assert.match(html, /<label for="([^"]+)"[^>]*>Name<\/label><input[^>]*id="\1"/);
    assert.match(html, /value="Ada"/);
    assert.match(html, /rows="12"/);
    assert.match(html, /type="checkbox"[^>]*checked=""/);
    assert.match(html, /type="range"[^>]*min="1" max="5"[^>]*value="5"/);
  });

  void it("draws choices from strings and label-value objects", () => {
    const html = render(
      '<select label="Model" options={["a", {label: "Bee", value: "b"}]} defaultValue="b"/><segmented-control options={["x","y"]} defaultValue="y"/><radio-group label="Size" options={["S","M"]}/>',
    );
    assert.match(html, /<option value="b" selected="">Bee<\/option>/);
    assert.match(html, /role="group" aria-label="Field"/);
    assert.match(html, /aria-pressed="true"[^>]*>y</);
    assert.match(html, /<legend[^>]*>Size<\/legend>/);
    assert.equal(html.split('type="radio"').length - 1, 2);
  });

  void it("shows a long selected choice in full under its select", () => {
    const long = "Keep settings";
    const html = render(`<select options={["Short", "${long}"]} defaultValue="${long}"/>`);
    assert.match(html, new RegExp(`</select><span aria-hidden="true"[^>]*>${long}</span>`));
    assert.doesNotMatch(
      render('<select options={["Short"]} defaultValue="Short"/>'),
      /<\/select><span/,
    );
  });

  void it("keeps send buttons off while the block streams or the chat is busy", () => {
    const form = "<form><input label=a /><button>Go</button></form>";
    assert.match(render(form, { open: true }), /disabled=""/);
    assert.match(render(form, { busy: true }), /disabled=""/);
    assert.doesNotMatch(render(form), /disabled=""/);
  });

  void it("draws no button outside a form but a copy button, so no button suggests a message", () => {
    const html = render('<row><button>Compare the top two</button><button label="Next"/></row>');
    assert.doesNotMatch(html, /<button|Compare|Next/);
    assert.match(render("<button copy>abc</button>"), /<button[^>]*>abc<\/button>/);
    assert.match(
      render("<form><input label=a /><button>Send</button></form>"),
      /<button[^>]*>Send<\/button>/,
    );
  });

  void it("draws no box for a block that held only suggestion buttons", () => {
    assert.equal(render("<row><button>Compare</button><button>Next</button></row>"), "");
    assert.equal(render("<button>Compare</button>"), "");
    const html = render("<card><text>Pick one</text><row><button>A</button></row></card>");
    assert.match(html, /Pick one/);
    assert.doesNotMatch(html, /<button|flex-row/);
  });

  void it("drops a form with no field, as its button only sends its label", () => {
    assert.equal(render("<form><button>Compare the top two</button></form>"), "");
    const html = render("<card><text>Hi</text><form><row><button>Go</button></row></form></card>");
    assert.match(html, /Hi/);
    assert.doesNotMatch(html, /<button|<form/);
    assert.match(
      render("<form><row><input label=a /></row><button>Go</button></form>"),
      />Go<\/button>/,
    );
  });

  void it("drops a form whose only field never draws", () => {
    for (const source of [
      "<form><select label=a /><button>Do X</button></form>",
      "<form><button><input label=a />Do X</button></form>",
      "<form><table><input label=a /></table><button>Do X</button></form>",
      "<form><table><tr><input label=a /></tr></table><button>Do X</button></form>",
      "<form><list><input label=a /></list><button>Do X</button></form>",
      "<form><badge><input label=a /></badge><button>Do X</button></form>",
    ])
      assert.doesNotMatch(render(source), /Do X/, source);
    for (const source of [
      "<form><table><tr><td><input label=a /></td></tr></table><button>Do X</button></form>",
      "<form><tr><input label=a /></tr><button>Do X</button></form>",
      "<form><list><list-item><input label=a /></list-item></list><button>Do X</button></form>",
      '<form><select label=a options={["x"]} /><button>Do X</button></form>',
    ])
      assert.match(render(source), />Do X<\/button>/, source);
  });

  void it("keeps an element that shows its props when its only buttons drop", () => {
    const stat = render('<stat label="Score"><button>Next</button></stat>');
    assert.match(stat, /Score/);
    assert.doesNotMatch(stat, /Next/);
    const grid = render(
      "<grid><grid-item span={2}><button>Next</button></grid-item><grid-item>b</grid-item></grid>",
    );
    assert.match(grid, /grid-column:span 2 \/ span 2/);
    assert.match(
      render("<grid><box><button>Next</button></box><box>b</box></grid>"),
      /<div[^>]*><\/div>/,
    );
  });

  void it("reads copy as a flag, so only copy or copy={true} makes a copy button", () => {
    for (const value of ["={0}", "={null}", '=""', '="0"', '="no"', "={false}"])
      assert.equal(render(`<button copy${value}>abc</button>`), "", value);
    for (const value of ["", "={true}", '="true"'])
      assert.match(render(`<button copy${value}>abc</button>`), />abc<\/button>/, value);
  });

  void it("keeps a form's buttons off until the form closes", () => {
    assert.match(
      render('<form><input label="a"/><button>Send</button>', { open: true }),
      /disabled=""/,
    );
    assert.match(render("<form><input label=a /><button>Send</button>"), /disabled=""/);
    assert.doesNotMatch(
      render("<form><input label=a /><button>Send</button></form>"),
      /disabled=""/,
    );
  });

  void it("draws no event handler or html from the source", () => {
    const html = render(
      '<form><input label=a /><button onClick="alert(1)" dangerouslySetInnerHTML={{__html: "<img>"}}>Go</button></form>',
    );
    assert.match(html, />Go<\/button>/);
    assert.doesNotMatch(html, /onclick|alert|<img/i);
  });
});

void describe("UiBlock SPEC props", () => {
  void it("frames a card by its variant, with a shadow on request", () => {
    assert.match(render("<card>a</card>"), /border border-border bg-card/);
    // The block's own frame has a border too, so the checks look at the card's class only.
    const card = (html: string) =>
      /<div class="min-w-0 flex flex-col([^"]*)"/.exec(html)?.[1] ?? "";
    const soft = render("<card variant=soft shadow>a</card>");
    assert.doesNotMatch(card(soft), /border/);
    assert.match(card(soft), /shadow-sm bg-muted\/50/);
    const ghost = render('<card variant="ghost">a</card>');
    assert.doesNotMatch(card(ghost), /bg-|border/);
    assert.doesNotMatch(ghost, /padding/);
  });

  void it("lays out a grid by rows, min child width and row span", () => {
    const html = render(
      "<grid rows={2} minChildWidth={160} rowGap={1}><grid-item rowSpan={2}>a</grid-item><grid-item>b</grid-item></grid>",
    );
    assert.match(
      html,
      /grid-template-columns:repeat\(auto-fill, minmax\(min\(160px, 100%\), 1fr\)\)/,
    );
    assert.match(html, /grid-template-rows:repeat\(2, auto\)/);
    assert.match(html, /row-gap:0.25rem/);
    assert.match(html, /grid-row:span 2 \/ span 2/);
  });

  void it("makes a text a heading from its level, and title stays level 3", () => {
    assert.match(render("<text headingLevel={2}>A</text>"), /role="heading" aria-level="2"/);
    assert.doesNotMatch(render("<text headingLevel={9}>A</text>"), /role="heading"/);
    assert.match(render("<title>A</title>"), /role="heading" aria-level="3"/);
  });

  void it("aligns, marks and cuts text by its SPEC props", () => {
    const html = render('<text textAlign="center" italic truncate>A</text>');
    assert.match(html, /text-center/);
    assert.match(html, /italic/);
    assert.match(html, /truncate/);
    // A cut hides text, so a text that holds a block element is never cut.
    assert.doesNotMatch(render("<text truncate><row>a</row></text>"), /truncate/);
  });

  void it("draws a spacer that grows, a divider by its props, and a bold weight", () => {
    assert.match(render("<row><spacer minSize={2}/>a</row>"), /flex:1 1 0%;min-width:0.5rem/);
    const hr = render('<divider color="danger" size={2} spacing={2}/>');
    assert.match(hr, /border-destructive/);
    assert.match(hr, /border-top-width:2px;margin-block:0.5rem/);
    assert.match(render('<bold weight="medium">a</bold>'), /<strong class="font-medium">/);
    assert.match(render('<bold weight="x">a</bold>'), /<strong class="font-semibold">/);
  });

  void it("numbers a list from start, hides its marker, and shows item labels", () => {
    const html = render(
      '<list start={3} gap={2}><list-item label="One" description="first">x</list-item></list>',
    );
    assert.match(html, /<ol[^>]*start="3"/);
    assert.match(html, /gap:0.5rem/);
    assert.match(html, />One<\/div><span[^>]*>x<\/span><div[^>]*>first</);
    assert.match(render('<list marker="none"><item>a</item></list>'), /<ul[^>]*list-none/);
  });

  void it("shows a link title, math from its value, and a sized spinner", () => {
    assert.match(render('<link href="https://a.example" title="Docs">a</link>'), /title="Docs"/);
    assert.match(render('<math value="x^2"></math>'), /<code dir="ltr">x\^2<\/code>/);
    assert.match(render('<loading size="lg"/>'), /size-6/);
  });

  void it("styles a button by size, block, pill and color, and keeps a loading one off", () => {
    const html = render('<button copy size="lg" block pill color="danger">Delete</button>');
    assert.match(html, /data-variant="destructive"/);
    assert.match(html, /data-size="lg"/);
    assert.match(html, /w-full/);
    assert.match(html, /rounded-full/);
    assert.match(
      render("<form><input label=a /><button loading>Go</button></form>"),
      /disabled=""/,
    );
    assert.match(
      render("<form><input label=a /><button disabled>Go</button></form>"),
      /disabled=""/,
    );
    assert.doesNotMatch(render("<form><input label=a /><button>Go</button></form>"), /disabled=""/);
  });

  void it("starts fields from value, reads inputType and defaultChecked, and turns fields off", () => {
    const html = render(
      '<input label="A" value="Ada" inputType="email" disabled/><checkbox label="B" defaultChecked/><select label="C" options={["x","y"]} value="y"/>',
    );
    assert.match(html, /type="email"/);
    assert.match(html, /value="Ada"/);
    assert.match(html, /disabled=""/);
    assert.match(html, /type="checkbox"[^>]*checked=""/);
    assert.match(html, /<option value="y" selected="">/);
  });

  void it("lays a radio group in a row on request", () => {
    assert.match(
      render('<radio-group direction="row" options={["a","b"]}/>'),
      /flex-row flex-wrap/,
    );
  });
});
