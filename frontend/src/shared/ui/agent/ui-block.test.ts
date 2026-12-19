import { describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  rawText,
  MAX_DEPTH,
  MAX_ELEMENTS,
  MAX_SOURCE,
  parseLiteral,
  parseUiBlock,
  parseUiSource,
  uiText,
  type UiElement,
  type UiNode,
} from "./ui-block.ts";

const el = (node: UiNode | undefined): UiElement => {
  assert.equal(node?.kind, "element", JSON.stringify(node));
  return node as UiElement;
};

void describe("parseUiBlock", () => {
  void it("drops the indent and the line breaks around indented markup", () => {
    const nodes = parseUiBlock(
      "<stack>\n  <text>\n    Hello there\n    second line\n  </text>\n  <table><tr>\n    <td>\n      a\n    </td>\n  </tr></table>\n</stack>",
    );
    const stack = el(nodes[0]);
    assert.deepEqual(el(stack.children[0]).children, [
      { kind: "text", text: "Hello there\nsecond line" },
    ]);
    const td = el(el(el(stack.children[1]).children[0]).children[0]);
    assert.deepEqual(td.children, [{ kind: "text", text: "a" }]);
  });

  void it("parses a long whitespace run in linear time", () => {
    const started = Date.now();
    const nodes = parseUiBlock(`<text>a${"\n ".repeat(100_000)}b</text>`);
    assert.ok(Date.now() - started < 1000);
    assert.deepEqual(el(nodes[0]).children, [{ kind: "text", text: "a\n\nb" }]);
  });

  void it("reads a complete block into a tree", () => {
    const nodes = parseUiBlock(
      '<row><stat label="Score" value="0.82" delta="+0.05"/><badge tone="success">best</badge></row>',
    );
    const row = el(nodes[0]);
    assert.equal(row.tag, "row");
    assert.deepEqual(el(row.children[0]).props, { label: "Score", value: "0.82", delta: "+0.05" });
    assert.equal(uiText(row.children[1] as UiNode), "best");
  });

  void it("closes tags that the text leaves open", () => {
    const nodes = parseUiBlock("<list><item>one<item>two");
    const list = el(nodes[0]);
    assert.equal(list.tag, "list");
    assert.deepEqual(
      list.children.map((child) => uiText(child)),
      ["one", "two"],
    );
    assert.equal(el(list.children[1]).closed, false);
  });

  void it("holds back a half-typed tag while the block streams", () => {
    for (const cut of [
      '<row><stat label="Sc',
      "<row><st",
      "<row><",
      "<row></ro",
      '<row><stat label="a>b',
    ]) {
      const nodes = parseUiBlock(cut, true);
      const row = el(nodes[0]);
      assert.equal(row.children.length, 0, cut);
    }
  });

  void it("shows a half-typed tag as text once the block ends", () => {
    const nodes = parseUiBlock("<text>a <st</text>");
    assert.equal(uiText(el(nodes[0])), "a <st");
  });

  void it("keeps a lone < in streaming text", () => {
    const nodes = parseUiBlock("<text>a < b and more", true);
    assert.equal(uiText(el(nodes[0])), "a < b and more");
  });

  void it("never throws on any prefix of a block", () => {
    const block =
      '<stack><text tone="muted">Pick one</text><table><tr><th>A</th><td>1 &amp; 2</td></tr></table><button>Use A</button></stack>';
    for (let i = 0; i <= block.length; i++) {
      assert.doesNotThrow(() => parseUiBlock(block.slice(0, i), true));
      assert.doesNotThrow(() => parseUiBlock(block.slice(0, i), false));
    }
  });

  void it("keeps the first nodes the same while later ones stream in", () => {
    const early = parseUiBlock('<row><stat label="A" value="1"/>', true);
    const later = parseUiBlock('<row><stat label="A" value="1"/><stat label="B"', true);
    assert.deepEqual(el(later[0]).children[0], el(early[0]).children[0]);
  });

  void it("shows unknown tags as plain text", () => {
    const nodes = parseUiBlock("<text><blink>hi</blink></text>");
    assert.equal(uiText(el(nodes[0])), "<blink>hi</blink>");
  });

  void it("shows a script tag as text, never as an element", () => {
    const nodes = parseUiBlock("<script>alert(1)</script><img src=x onerror=alert(1)>");
    assert.ok(
      nodes.every((n) => n.kind === "text"),
      JSON.stringify(nodes),
    );
    assert.equal(
      nodes.map((n) => uiText(n)).join(""),
      "<script>alert(1)</script><img src=x onerror=alert(1)>",
    );
  });

  void it("drops event handlers, styles and links from allowed tags", () => {
    const nodes = parseUiBlock(
      '<button copy onclick="alert(1)" onClick={() => alert(1)} href="javascript:alert(1)" style="x" ONMOUSEOVER="y" dangerouslySetInnerHTML={{__html: "x"}}>Go</button>',
    );
    assert.deepEqual(el(nodes[0]).props, { copy: true });
  });

  void it("drops a button's send payload, so a button only carries its visible label", () => {
    const nodes = parseUiBlock('<button send="Yes, delete everything">Show details</button>');
    assert.deepEqual(el(nodes[0]).props, {});
    assert.equal(uiText(el(nodes[0])), "Show details");
  });

  void it("decodes entities only into text, never into tags", () => {
    const nodes = parseUiBlock("<text>&lt;script&gt;alert(1)&lt;/script&gt;</text>");
    const text = el(nodes[0]);
    assert.equal(text.children.length, 1);
    assert.equal(uiText(text), "<script>alert(1)</script>");
  });

  void it("does not let an object key pass as a tag", () => {
    const nodes = parseUiBlock("<constructor>x</constructor><__proto__>y</__proto__>");
    assert.ok(nodes.every((n) => n.kind === "text"));
  });

  void it("stops drawing elements past the depth limit", () => {
    const nodes = parseUiBlock("<stack>".repeat(MAX_DEPTH + 10) + "deep");
    let depth = 0;
    let node: UiNode | undefined = nodes[0];
    while (node?.kind === "element") {
      depth += 1;
      node = node.children[0];
    }
    assert.ok(depth <= MAX_DEPTH, String(depth));
  });

  void it("ignores a closing tag with no open match", () => {
    const nodes = parseUiBlock("</row><text>ok</text>");
    assert.equal(nodes.length, 1);
    assert.equal(uiText(el(nodes[0])), "ok");
  });

  void it("does not draw a half-typed closing fence as text", () => {
    for (const tail of ["\n`", "\n``", "\n~", "\n~~", "\n  ``"]) {
      const nodes = parseUiBlock(`<text>Hi</text>${tail}`, true);
      assert.equal(nodes.length, 1, JSON.stringify(nodes));
    }
    assert.equal(parseUiBlock("<text>Hi</text>\n``", false).length, 2);
    assert.equal(uiText(el(parseUiBlock("<text>a `b`</text>", true)[0])), "a `b`");
  });

  void it("shows the closing tag of an over-limit tag as text, so it cannot close an outer element", () => {
    const deep = "<stack>".repeat(MAX_DEPTH) + "<text>inner</text>after</stack>";
    let node = el(parseUiBlock(deep)[0]);
    for (let depth = 1; depth < MAX_DEPTH; depth++) node = el(node.children[0]);
    assert.equal(uiText(node), "<text>inner</text>after");
    assert.equal(node.children.length, 1, JSON.stringify(node.children));

    const many =
      "<row>" +
      "<badge>x</badge>".repeat(MAX_ELEMENTS - 1) +
      "<text>a</text>b</row><badge>c</badge>";
    const nodes = parseUiBlock(many);
    assert.equal(nodes.length, 2, "the outer row closed only at its own </row>");
    const row = el(nodes[0]);
    assert.equal(row.children.length, MAX_ELEMENTS);
    assert.deepEqual(row.children.at(-1), { kind: "text", text: "<text>a</text>b" });
    assert.deepEqual(nodes[1], { kind: "text", text: "<badge>c</badge>" });
  });

  void it("does not draw a half-typed closing run of a longer fence as text", () => {
    for (const tail of ["\n```", "\n````", "\n~~~~~"]) {
      const nodes = parseUiBlock(`<text>Hi</text>${tail}`, true);
      assert.equal(nodes.length, 1, JSON.stringify(nodes));
    }
    assert.equal(parseUiBlock("<text>Hi</text>\n```", false).length, 2);
  });

  void it("marks an element closed only when the source closes it", () => {
    const [done, self, cut] = [
      parseUiBlock("<button>Delete the draft</button>"),
      parseUiBlock('<stat label="A" value="1"/>'),
      parseUiBlock("<button>Delete the"),
    ];
    assert.equal(el(done[0]).closed, true);
    assert.equal(el(self[0]).closed, true);
    assert.equal(el(cut[0]).closed, false);
    // An outer closing tag ends the button, but the button itself was never closed.
    const row = el(parseUiBlock("<row><button>Delete the</row>")[0]);
    assert.equal(row.closed, true);
    assert.equal(el(row.children[0]).closed, false);
  });

  void it("checks a long unclosed quote in linear time", () => {
    const input = `<stat a="${"w ".repeat(8000)}" !`;
    const start = performance.now();
    parseUiBlock(input, true);
    parseUiBlock(input, false);
    // Quadratic matching took about a second here; linear takes well under a millisecond.
    assert.ok(performance.now() - start < 50, `${performance.now() - start} ms`);
  });

  void it("reads quoted, bare and {literal} props", () => {
    const [node] = parseUiBlock(
      `<slider name='temp' label="Heat" min={0} max={1.5e1} step={-0.5} defaultValue={2} />` +
        `<select options={["a", 'b', {label: "C", "value": 3,},]} />`,
    );
    assert.deepEqual(el(node).props, {
      name: "temp",
      label: "Heat",
      min: 0,
      max: 15,
      step: -0.5,
      defaultValue: 2,
    });
    const select = el(
      parseUiBlock(`<select options={["a", 'b', {label: "C", "value": 3,},]} />`)[0],
    );
    assert.deepEqual(select.props.options, ["a", "b", { label: "C", value: 3 }]);
  });

  void it("matches prop names in any case, with or without dashes", () => {
    const [node] = parseUiBlock('<box max-width="320px" MINHEIGHT={40} aria_label="Panel"/>');
    assert.deepEqual(el(node).props, { maxWidth: "320px", minHeight: 40, ariaLabel: "Panel" });
  });

  void it("drops a {…} prop that is not a literal, and never runs it", () => {
    const { nodes, diagnostics } = parseUiSource(
      "<text size={big} color={`${x}`} weight={f()} tone={[1, ...a]} align={<text/>}>hi</text>",
    );
    assert.deepEqual(el(nodes[0]).props, {});
    assert.equal(uiText(el(nodes[0])), "hi");
    assert.equal(diagnostics.filter((d) => d.code === "unsupported_expression").length, 5);
  });

  void it("keeps a __proto__ key of a literal as plain data", () => {
    const value = parseLiteral('{"__proto__": {"polluted": true}, constructor: 1}') as Record<
      string,
      unknown
    >;
    assert.equal(Object.getPrototypeOf(value), Object.prototype);
    assert.equal(({} as Record<string, unknown>).polluted, undefined);
    assert.deepEqual(Object.keys(value), ["__proto__", "constructor"]);
  });

  void it("reads literals and refuses everything else", () => {
    assert.equal(parseLiteral(" 'a\\nb\\u0041' "), "a\nbA");
    assert.equal(parseLiteral("`plain`"), "plain");
    assert.deepEqual(parseLiteral("[true, false, null, .5]"), [true, false, null, 0.5]);
    for (const bad of [
      "",
      "x",
      "1 + 1",
      "[1,",
      "{a 1}",
      "true1",
      "'open",
      "alert(1)",
      "new Date()",
    ])
      assert.equal(parseLiteral(bad), undefined, bad);
    assert.equal(parseLiteral("[".repeat(80) + "]".repeat(80)), undefined, "past the depth cap");
  });

  void it("maps tag aliases to one element, and closes them by any alias", () => {
    const nodes = parseUiBlock("<text><b>x</strong><em>y</i><s>z</del><u>w</U></text>");
    assert.deepEqual(
      el(nodes[0]).children.map((n) => el(n).tag),
      ["bold", "italic", "strikethrough", "underline"],
    );
    assert.ok(el(nodes[0]).children.every((n) => el(n).closed));
  });

  void it("reads fragments", () => {
    const nodes = parseUiBlock("<><text>a</text><text>b</text></>");
    const frag = el(nodes[0]);
    assert.equal(frag.tag, "fragment");
    assert.equal(frag.children.length, 2);
    assert.equal(frag.closed, true);
  });

  void it("keeps the text of code, math and escape as typed", () => {
    const nodes = parseUiBlock(
      "<code>if (a <b && c> d) {}</code><escape><button>not a button</button></escape><math>x<y</math>",
    );
    assert.deepEqual(
      nodes.map((n) => [el(n).tag, uiText(n), el(n).closed]),
      [
        ["code", "if (a <b && c> d) {}", true],
        ["escape", "<button>not a button</button>", true],
        ["math", "x<y", true],
      ],
    );
    // While it streams, the first marks of the closing tag do not show.
    assert.equal(uiText(parseUiBlock("<code>a < b</co", true)[0]!), "a < b");
    assert.equal(el(parseUiBlock("<code>a", true)[0]).closed, false);
  });

  void it("reads a key prop as the element's identity, not as a prop", () => {
    const [node] = parseUiBlock('<card key="plan-a" padding={2}/><card key={7}/>');
    assert.equal(el(node).key, "plan-a");
    assert.deepEqual(el(node).props, { padding: 2 });
    assert.equal(el(parseUiBlock("<card key={7}/>")[0]).key, "7");
  });

  void it("holds back a half-typed {literal} or quote while streaming", () => {
    for (const cut of [
      '<row><select options={["a", "b',
      "<row><slider min={",
      "<row><input name=",
      "<row><input /",
    ]) {
      const row = el(parseUiBlock(cut, true)[0]);
      assert.equal(row.children.length, 0, cut);
    }
  });

  void it("shows a tag that never ends as text once the block ends", () => {
    const { nodes, diagnostics } = parseUiSource('<text>a</text><select options={["a"');
    assert.equal(nodes.length, 2);
    assert.deepEqual(nodes[1], { kind: "text", text: '<select options={["a"' });
    assert.ok(diagnostics.some((d) => d.code === "unterminated_tag"));
  });

  void it("reports stray closing tags and blocks left open", () => {
    const { diagnostics } = parseUiSource("</row><card><text>a");
    assert.deepEqual(
      diagnostics.map((d) => d.code),
      ["mismatched_close", "unclosed_block"],
    );
    assert.deepEqual(
      parseUiSource("<card>a", true).diagnostics,
      [],
      "a streaming block is not done yet",
    );
  });

  void it("drops hidden format characters, so a label sends only what it shows", () => {
    const nodes = parseUiBlock(
      '<button label="\u2067a\u2069"/><button>\u202Eetaled\u200F</button>',
    );
    assert.equal(uiText(el(nodes[1])), "etaled");
    assert.equal(el(nodes[0]).props.label, "a");
    assert.equal(
      uiText(el(parseUiBlock("<button>Pay \u200F12 34\u200F</button>")[0])),
      "Pay 12 34",
    );
    const tags = [..."push"].map((c) => String.fromCodePoint(0xe0000 + c.charCodeAt(0))).join("");
    assert.equal(
      uiText(el(parseUiBlock(`<button>Yes${tags}\u200B\u00AD\u200D</button>`)[0])),
      "Yes",
    );
  });

  void it("drops a joiner that a stray selector kept, and a keycap selector with no keycap", () => {
    const text = (source: string) => uiText(el(parseUiBlock(`<text>${source}</text>`)[0]));
    assert.equal(text("a\uFE0F\u200D\u{1F44D}"), "a\u{1F44D}");
    assert.equal(text("1\uFE0F0\uFE0F0"), "100");
    assert.equal(text("1\uFE0F\u20E3"), "1\uFE0F\u20E3");
  });

  void it("keeps a joiner or style selector only where it shapes a glyph", () => {
    const label = (source: string) => uiText(el(parseUiBlock(`<button>${source}</button>`)[0]));
    assert.equal(label("Yes\u200D\u200C\u200D\uFE0F\uFE0E ok"), "Yes ok");
    const family = "\u{1F468}\u200D\u{1F469}\u200D\u{1F467}";
    assert.equal(label(family), family);
    assert.equal(label("\u2764\uFE0F\uFE0F 1\uFE0F\u20E3"), "\u2764\uFE0F 1\uFE0F\u20E3");
    const persian = "\u0645\u06CC\u200C\u062E\u0648\u0627\u0647\u0645";
    assert.equal(label(persian), persian);
    const hebrew = String.fromCodePoint(0x5e9, 0x200c, 0x5dc);
    assert.equal(label(hebrew), String.fromCodePoint(0x5e9, 0x5dc));
    const sinhala = "\u0DC1\u0DCA\u200D\u0DBB\u0DD3";
    assert.equal(label(sinhala), sinhala);
    assert.equal(label("a\u200Db"), "ab");
    const halfForm = "\u0915\u094D\u200D\u0937";
    assert.equal(label(halfForm), halfForm);
    assert.equal(label("\u0BA4\u200C\u0BAE\u200C\u0B95"), "\u0BA4\u0BAE\u0B95");
    assert.equal(label("\u0BA4\u200DA \u0645\u200Ca"), "\u0BA4A \u0645a");
    const chillu = "\u0D15\u0D4D\u200D";
    assert.equal(label(chillu), chillu);
    assert.equal(label("\u0915\u094D\u200D\u094D\u200D\u0937"), "\u0915\u094D\u094D\u200D\u0937");
    assert.equal(label("\u0D15\u0D4D\u200D\u0D4D\u200D"), "\u0D15\u0D4D\u0D4D\u200D");
  });

  void it("reads the last copy of a label prop at the depth limit too", () => {
    const deep = "<box>".repeat(MAX_DEPTH);
    const outer = el(
      parseUiBlock(`<button>Outer${deep}<button label="a" label>Y</button> after`)[0],
    );
    assert.equal(outer.closed, false);
    const fill = "<divider/>".repeat(MAX_ELEMENTS - 1);
    const kept = parseUiBlock(
      `${fill}<button>Go <button label="A" label={x}></button> now</button>`,
    );
    const last = el(kept[kept.length - 1]!);
    assert.equal(last.tag, "button");
    assert.equal(uiText(last), 'Go <button label="A" label={x}></button> now');
    assert.equal(last.closed, true);
    const deepLabel = parseUiBlock(`${deep}<button label="Go">t</button>`);
    assert.equal(uiText(el(deepLabel[0]!)), '<button label="Go">t</button>');
  });

  void it("closes an unquoted label or value prop past the element limit", () => {
    const fill = "<divider/>".repeat(MAX_ELEMENTS - 1);
    for (const [name, prop] of [
      ["button", "label"],
      ["checkbox", "label"],
      ["stat", "value"],
    ] as const) {
      // The inner tag past the limit closes at its prop, so the last close tag is the outer's.
      const nodes = parseUiBlock(
        `${fill}<${name}>Outer <${name} ${prop}=X><divider/> after</${name}>`,
      );
      const outer = el(nodes[nodes.length - 1]);
      assert.equal(outer.tag, name);
      assert.equal(outer.closed, true, name);
      assert.equal(uiText(outer), `Outer <${name} ${prop}=X><divider/> after`);
    }
  });

  void it("ends an open list item when the next one starts", () => {
    const list = el(parseUiBlock("<list><li>a<li>b</list>")[0]);
    assert.deepEqual(
      list.children.map((child) => uiText(child)),
      ["a", "b"],
    );
    assert.equal(el(list.children[0]).closed, true);
  });

  void it("closes a stat with a value prop at its open tag, and keeps a stat's content", () => {
    const nodes = parseUiBlock('<stat label="Score" value="1"><text>after</text>');
    assert.equal(nodes.length, 2);
    assert.equal(el(nodes[0]).closed, true);
    const old = parseUiSource('<stat label="Score">0.82</stat>');
    assert.equal(uiText(el(old.nodes[0])), "0.82");
    assert.deepEqual(old.diagnostics, []);
    const nested = parseUiBlock('<stat label="a"><stat value="1"></stat>tail</stat>');
    assert.equal(nested.length, 1);
    assert.equal(uiText(el(nested[0])), "tail");
    assert.equal(el(nested[0]).closed, true);
  });

  void it("keeps a short close tag that closes nothing as text", () => {
    const { nodes, diagnostics } = parseUiSource("<text>a </b> b</text>");
    assert.equal(uiText(el(nodes[0])), "a </b> b");
    assert.deepEqual(diagnostics, []);
    assert.deepEqual(parseUiBlock("x </b> y"), [{ kind: "text", text: "x </b> y" }]);
    assert.deepEqual(parseUiBlock("x </button> y"), [{ kind: "text", text: "x  y" }]);
  });

  void it("draws a run of blank lines as one blank line", () => {
    const text = (source: string) => uiText(el(parseUiBlock(`<text>${source}</text>`)[0]));
    assert.equal(text(`a${"\n".repeat(5000)}b`), "a\n\nb");
    assert.equal(text("a\n \u00A0 \n\u2028\r\n\rb"), "a\n\nb");
    assert.equal(text("a\nb"), "a\nb");
    assert.equal(text("a\n\u2800\u2800\n\nb"), "a\n\nb");
    const pieces = el(parseUiBlock(`<text>.${"\u2800\n\u2800<b/>".repeat(50)}</text>`)[0]);
    assert.equal(pieces.children.filter((child) => child.kind === "text").length, 1);
    assert.equal(rawText(el(parseUiBlock(`<escape>a${"\n".repeat(500)}b</escape>`)[0])), "a\n\nb");
  });

  void it("lets a void or labeled tag past the depth limit wait for no close tag", () => {
    const deep = "<col>".repeat(MAX_DEPTH + 1);
    const nodes = parseUiBlock(
      `${deep}<button label="x"><input/>${"</col>".repeat(MAX_DEPTH + 1)}<button>Real</button>`,
    );
    const button = el(nodes[1]);
    assert.equal(button.tag, "button");
    assert.equal(uiText(button), "Real");
    assert.equal(button.closed, true); // A label that is not a literal gives no label, so that tag waits for its close.
    const named = parseUiBlock(
      `${deep}<button label={foo}>Go</button>${"</col>".repeat(MAX_DEPTH + 1)}<button>Real</button>`,
    );
    assert.equal(uiText(el(named[1])), "Real");
  });

  void it("drops hidden characters that a literal escape builds", () => {
    const [button] = parseUiBlock('<button label={"\\u202Eetaled\\uDB40\\uDC41\\uFE01\\u0000"}/>');
    assert.equal(el(button).props.label, "etaled");
    const [select] = parseUiBlock('<select options={["\\u200Bx"]}/>');
    assert.deepEqual(el(select).props.options, ["x"]);
    assert.equal(uiText(el(parseUiBlock("<button>Yes\u{E0101}\uFE01\u3164</button>")[0])), "Yes");
  });

  void it("closes a control or divider at its tag, as HTML void tags do", () => {
    const [form] = parseUiBlock(
      '<form><input label="a"><select label="b"></select><hr><button>Go</button></form>',
    );
    assert.deepEqual(
      el(form).children.map((n) => el(n).tag),
      ["input", "select", "divider", "button"],
    );
    assert.ok(el(form).children.every((n) => el(n).closed));
    assert.deepEqual(parseUiSource('<input label="a"></input>').diagnostics, []);
    const [box] = parseUiBlock(
      '<form><checkbox label="Agree"><input label="b"/><button label="Go"></button><checkbox>c</checkbox></form>',
    );
    assert.deepEqual(
      el(box).children.map((n) => el(n).tag),
      ["checkbox", "input", "button", "checkbox"],
    );
    assert.equal(uiText(el(el(box).children[3])), "c");
    assert.deepEqual(parseUiSource('<checkbox label="a"></checkbox>').diagnostics, []);
  });

  void it("keeps the space between inline marks, and drops it between blocks", () => {
    assert.equal(uiText(el(parseUiBlock("<text><b>a</b> <i>b</i></text>")[0])), "a b");
    assert.equal(uiText(el(parseUiBlock("<button><b>Run</b> <i>now</i></button>")[0])), "Run now");
    assert.equal(uiText(el(parseUiBlock("<button><b>Delete </b>all</button>")[0])), "Delete all");
    assert.equal(uiText(el(parseUiBlock("<td><b>a</b> <code>x</code></td>")[0])), "a x");
    assert.equal(el(parseUiBlock("<col><card/> <card/></col>")[0]).children.length, 2);
  });

  void it("keeps the first spaces of code", () => {
    assert.equal(rawText(el(parseUiBlock("<code>\n  indented\n</code>")[0])), "  indented");
  });

  void it("reads entities in code and escape, and keeps tags there as text", () => {
    assert.equal(
      rawText(el(parseUiBlock("<code>&lt;div&gt; <b>x</b></code>")[0])),
      "<div> <b>x</b>",
    );
    assert.equal(rawText(el(parseUiBlock("<escape>a &amp; b</escape>")[0])), "a & b");
  });

  void it("reads a comparison as text, not as a short tag with unknown words", () => {
    const nodes = parseUiBlock("<text>if a<b and c>d then</text>");
    assert.equal(uiText(el(nodes[0])), "if a<b and c>d then");
    assert.equal(el(nodes[0]).children.length, 1);
    assert.equal(el(parseUiBlock("<b>bold</b>")[0]).tag, "bold");
    const k = 20_000;
    const started = performance.now();
    parseUiSource("<b a c={".repeat(k) + "}>".repeat(k));
    assert.ok(performance.now() - started < 1000);
  });

  void it("turns lone surrogates into a replacement mark, and wide spaces into plain spaces", () => {
    const text = (source: string) => uiText(el(parseUiBlock(`<text>${source}</text>`)[0]));
    assert.equal(el(parseUiBlock('<button label={"Yes\\uD800"}/>')[0]).props.label, "Yes\uFFFD");
    assert.equal(text(`a${"\u00A0\u2003\u1680\u202F".repeat(3)}b`), "a            b");
    assert.equal(text("a\u3000b"), "a\u3000b");
    assert.equal(text(`a${"\n\u{1D159}".repeat(300)}.b`), "a\n\n.b");
    assert.equal(text("a\u{13430}\u{1343F}\uFFF9\u{110BD}b"), "ab");
  });

  void it("reports an unclosed raw tag, and hides a half-typed raw close while streaming", () => {
    assert.deepEqual(
      parseUiSource("<code>abc").diagnostics.map((d) => d.code),
      ["unclosed_block"],
    );
    assert.deepEqual(
      parseUiSource("<card><code>abc").diagnostics.map((d) => d.code),
      ["unclosed_block"],
    );
    assert.deepEqual(parseUiSource("<code>abc", true).diagnostics, []);
    for (const tail of ["</code ", "</code\n"]) {
      assert.equal(rawText(el(parseUiBlock(`<code>a${tail}`, true)[0])), "a");
    }
  });

  void it("closes a tag by its prop only when the prop is text or a number", () => {
    const button = el(parseUiBlock("<button label>Delete</button>")[0]);
    assert.equal(uiText(button), "Delete");
    assert.equal(button.closed, true);
    assert.equal(uiText(el(parseUiBlock("<stat value={null}>5</stat>")[0])), "5");
    assert.equal(el(parseUiBlock("<stat value={5}>x")[0]).closed, true);
  });

  void it("records at most 100 diagnostics", () => {
    assert.equal(parseUiSource("<b>".repeat(5000)).diagnostics.length, 100);
  });

  void it("cuts a source past the size cap", () => {
    const { nodes, diagnostics } = parseUiSource(`<text>${"a".repeat(MAX_SOURCE)}</text>`);
    assert.equal(uiText(el(nodes[0])).length, MAX_SOURCE - "<text>".length);
    assert.equal(diagnostics[0]?.code, "source_limit");
  });

  void it("reads nested open braces and quotes in linear time", () => {
    for (const unit of ["<a x={", '<a x="', "<b x={'", "<row x={{"]) {
      const input = unit.repeat(40_000) + "!";
      const start = performance.now();
      parseUiBlock(input, false);
      parseUiBlock(input, true);
      assert.ok(performance.now() - start < 1000, `${unit}: ${performance.now() - start} ms`);
    }
    // Each "<" sits inside the brace of the tag before it, and every tag ends invalid.
    const nested = "<a x={".repeat(40_000) + "}".repeat(40_000) + "!";
    const start = performance.now();
    parseUiBlock(nested);
    assert.ok(performance.now() - start < 1000, `${performance.now() - start} ms`);
  });
});

void describe("parseUiSource prop and text forms", () => {
  void it("reads an unquoted prop value as a string", () => {
    const nodes = parseUiBlock("<title size=lg weight=bold>Hi</title><divider size=2/>");
    assert.deepEqual(el(nodes[0]).props, { size: "lg", weight: "bold" });
    assert.deepEqual(el(nodes[1]).props, { size: "2" });
  });

  void it("keeps an unquoted value on a short name only when the element reads the prop", () => {
    const nodes = parseUiBlock("<b weight=bold>x</b> and a<b c=d>e");
    assert.deepEqual(el(nodes[0]).props, { weight: "bold" });
    assert.equal(
      uiText({ kind: "element", tag: "fragment", props: {}, children: nodes, closed: true }),
      "x and a<b c=d>e",
    );
  });

  void it("holds back an unquoted value that may still grow", () => {
    assert.deepEqual(parseUiBlock("<title size=l", true), []);
  });

  void it("reads the escapes of a double-quoted value as JSON does", () => {
    const nodes = parseUiBlock(
      String.raw`<text>a</text><button label="Say \"hi\"\n\u0041 \\ \q"/><button label='a\"b'/>`,
    );
    assert.equal(el(nodes[1]).props.label, 'Say "hi"\nA \\ q');
    // A single-quoted value is raw: its backslash stays, and its quote ends it.
    assert.equal(el(nodes[2]).props.label, 'a\\"b');
  });

  void it("drops a hidden character that an escape spells", () => {
    const nodes = parseUiBlock(String.raw`<button label="ok\u202Eetaled"/>`);
    assert.equal(el(nodes[0]).props.label, "oketaled");
  });

  void it("drops an event prop of any value form, with a diagnostic", () => {
    const { nodes, diagnostics } = parseUiSource(
      '<button onClick="send" on-hover onSubmit={1} label="Go"/>',
    );
    assert.deepEqual(el(nodes[0]).props, { label: "Go" });
    assert.equal(diagnostics.filter((d) => d.code === "unsupported_expression").length, 3);
  });

  void it("shows a string or number expression in text as its text", () => {
    const nodes = parseUiBlock('<text>a {"<b>&lt;"} {42} b</text>');
    assert.deepEqual(el(nodes[0]).children, [{ kind: "text", text: "a <b>&lt; 42 b" }]);
  });

  void it("drops a comment expression in text, with a diagnostic", () => {
    const { nodes, diagnostics } = parseUiSource("<text>a{/* note } */}b</text>");
    assert.equal(uiText(el(nodes[0])), "ab");
    assert.deepEqual(
      diagnostics.map((d) => d.code),
      ["unsupported_comment"],
    );
  });

  void it("shows any other expression in text as typed, with a diagnostic", () => {
    const { nodes, diagnostics } = parseUiSource("<text>{user.name} {a</text><text>b</text>");
    assert.equal(uiText(el(nodes[0])), "{user.name} {a");
    assert.equal(uiText(el(nodes[1])), "b");
    assert.deepEqual(
      diagnostics.map((d) => d.code),
      ["unsupported_expression"],
    );
  });

  void it("ends a code span before a drawn tag, at the top level and in a box", () => {
    const top = parseUiBlock("Press the ` key.\n<card><text>A</text></card>\nThen run `x`.");
    assert.deepEqual(
      top.map((node) => (node.kind === "text" ? "text" : node.tag)),
      ["text", "card", "text"],
    );
    assert.equal(uiText(top[2]!), "Then run `x`.");
    const source = "<card>Step ` one<text>A</text><text>B `c` d</text></card>";
    const card = el(parseUiBlock(source)[0]);
    assert.deepEqual(
      card.children.map((node) => (node.kind === "text" ? "text" : node.tag)),
      ["text", "text", "text"],
    );
    assert.equal(uiText(card.children[2]!), "B `c` d");
    // A card that drew stays a card when a later backtick streams in.
    assert.equal(el(parseUiBlock("a ` b<card>c</card>", true)[1]).tag, "card");
    assert.equal(el(parseUiBlock("a ` b<card>c</card> d `", true)[1]).tag, "card");
    const code = el(parseUiBlock("<text>Use `<b>x</b>` here</text>")[0]);
    assert.equal(el(code.children[1]).tag, "bold");
  });

  void it("does not hold back the rest for an open quote or comment while it streams", () => {
    for (const mark of ["{/*", "{'", '{"']) {
      const nodes = parseUiBlock(
        `<text>it's ${mark} here</text><text>B</text><text>C</text>`,
        true,
      );
      assert.deepEqual(
        nodes.map((node) => el(node).tag),
        ["text", "text", "text"],
        mark,
      );
      assert.equal(uiText(el(nodes[0])), `it's ${mark} here`);
    }
  });

  void it("keeps a stray brace or backtick as text, so the tags after it still draw", () => {
    for (const mark of ["{", "`", '{"']) {
      const nodes = parseUiBlock(
        `<text>Pick ${mark}one</text><select label="x" options={["a","b"]}/><button label="Go"/>`,
      );
      assert.deepEqual(
        nodes.map((node) => el(node).tag),
        ["text", "select", "button"],
        mark,
      );
      assert.equal(uiText(el(nodes[0])), `Pick ${mark}one`);
      assert.deepEqual(el(nodes[1]).props.options, ["a", "b"]);
    }
    const streamed = parseUiBlock('<text>Pick {one</text><select label="x"/>', true);
    assert.equal(el(streamed[1]).tag, "select");
  });

  void it("holds back an open expression while the block streams", () => {
    assert.equal(uiText(el(parseUiBlock('<text>a {"half', true)[0])), "a");
  });

  void it("holds back an open quote up to a whole drawn tag only", () => {
    for (const tail of ["<b", "<z>c", "<z>c</z>", "1 < 2"])
      assert.equal(uiText(el(parseUiBlock(`<text>a {"x ${tail}`, true)[0])), "a", tail);
    const nodes = parseUiBlock('<text>a {"x </text><text>B</text>', true);
    assert.deepEqual(
      nodes.map((node) => el(node).tag),
      ["text", "text"],
    );
  });

  void it("scans a run of open comments before one comment end in linear time", () => {
    const source = `<text>${"{/*".repeat(80_000)}*/<b>x</b>}</text>`;
    const start = performance.now();
    const nodes = parseUiBlock(source);
    assert.ok(performance.now() - start < 1000, `${performance.now() - start} ms`);
    assert.equal(el(el(nodes[0]).children[1]).tag, "bold");
  });

  void it("skips a bad tag's span when it looks for the next drawn tag", () => {
    const k = 16_000;
    const source = `<text>{"${"<b x={ ".repeat(k)}${"}".repeat(k)} !`;
    assert.ok(source.length >= 128_000);
    const start = performance.now();
    parseUiBlock(source, true);
    assert.ok(performance.now() - start < 500, `${performance.now() - start} ms`);
  });

  void it("keeps tags in code spans, fences and math as text", () => {
    const nodes = parseUiBlock(
      "<text>Use `<y>x</y>` and ``a`<z>`` or \\(x<y>z\\) and \\[{1}\\]</text>\n```\n<button>Hi</button>\n```\n<text>{1}</text>",
    );
    assert.equal(uiText(el(nodes[0])), "Use `<y>x</y>` and ``a`<z>`` or \\(x<y>z\\) and \\[{1}\\]");
    assert.equal(el(nodes[0]).children.length, 1);
    assert.equal(nodes[1]?.kind, "text");
    assert.match(uiText(nodes[1]!), /<button>Hi<\/button>/);
    assert.equal(uiText(el(nodes[2])), "1");
  });

  void it("treats a code span or math with no close as plain marks", () => {
    const nodes = parseUiBlock("<text>a ` b \\( c</text><b>d</b>");
    assert.equal(uiText(el(nodes[0])), "a ` b \\( c");
    assert.equal(el(nodes[1]).tag, "bold");
  });

  void it("scans many stray backticks and braces in near linear time", () => {
    const source = `<text>${"`a``b```c ".repeat(20_000)}${"{ \\( \\[ ".repeat(20_000)}</text>`;
    const start = performance.now();
    parseUiBlock(source);
    assert.ok(performance.now() - start < 1000, `${performance.now() - start} ms`);
  });

  void it("allows nesting to the SPEC depth of 64", () => {
    assert.equal(MAX_DEPTH, 64);
  });
});
