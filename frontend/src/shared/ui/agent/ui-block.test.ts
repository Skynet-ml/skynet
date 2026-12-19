import { describe, it } from "node:test";
import assert from "node:assert/strict";

import { parseUiBlock, uiText, type UiElement, type UiNode } from "./ui-block.ts";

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
    assert.deepEqual(el(nodes[0]).children, [{ kind: "text", text: `a${"\n".repeat(100_000)}b` }]);
  });

  void it("reads a complete block into a tree", () => {
    const nodes = parseUiBlock(
      '<row><stat label="Score" value="0.82" delta="+0.05"/><badge tone="success">best</badge></row>',
    );
    const row = el(nodes[0]);
    assert.equal(row.tag, "row");
    assert.deepEqual(el(row.children[0]).attrs, { label: "Score", value: "0.82", delta: "+0.05" });
    assert.equal(uiText(row.children[1] as UiNode), "best");
  });

  void it("closes tags that the text leaves open", () => {
    const nodes = parseUiBlock("<list><item>one<item>two");
    const list = el(nodes[0]);
    assert.equal(list.tag, "list");
    const first = el(list.children[0]);
    assert.equal(uiText(first), "onetwo");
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
      '<button copy onclick="alert(1)" href="javascript:alert(1)" style="x" ONMOUSEOVER="y">Go</button>',
    );
    assert.deepEqual(el(nodes[0]).attrs, { copy: "true" });
  });

  void it("drops a button's send payload, so a button only carries its visible label", () => {
    const nodes = parseUiBlock('<button send="Yes, delete everything">Show details</button>');
    assert.deepEqual(el(nodes[0]).attrs, {});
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
    const nodes = parseUiBlock("<stack>".repeat(20) + "deep");
    let depth = 0;
    let node: UiNode | undefined = nodes[0];
    while (node?.kind === "element") {
      depth += 1;
      node = node.children[0];
    }
    assert.ok(depth <= 8, String(depth));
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
    const deep = "<stack>".repeat(8) + "<text>inner</text>after</stack>";
    let node = el(parseUiBlock(deep)[0]);
    for (let depth = 1; depth < 8; depth++) node = el(node.children[0]);
    assert.equal(uiText(node), "<text>inner</text>after");
    assert.equal(node.children.length, 1, JSON.stringify(node.children));

    const many = "<row>" + "<badge>x</badge>".repeat(399) + "<text>a</text>b</row><badge>c</badge>";
    const nodes = parseUiBlock(many);
    assert.equal(nodes.length, 2, "the outer row closed only at its own </row>");
    const row = el(nodes[0]);
    assert.equal(row.children.length, 400);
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
});
