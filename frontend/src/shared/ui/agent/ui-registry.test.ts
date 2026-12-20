import { describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  canonicalProp,
  canonicalTag,
  isRawTag,
  startValue,
  UI_ELEMENTS,
  withDefaults,
} from "./ui-registry.ts";

void describe("ui registry", () => {
  void it("maps aliases and any case to the canonical tag", () => {
    assert.equal(canonicalTag("STRONG"), "bold");
    assert.equal(canonicalTag("del"), "strikethrough");
    assert.equal(canonicalTag("item"), "list-item");
    assert.equal(canonicalTag("Card"), "card");
  });

  void it("knows no tag outside the table, prototype names included", () => {
    for (const name of ["script", "iframe", "img", "style", "constructor", "__proto__", "toString"])
      assert.equal(canonicalTag(name), null, name);
  });

  void it("allows no event handler, style, html or src prop on any element", () => {
    for (const [tag, spec] of Object.entries(UI_ELEMENTS))
      for (const prop of spec.props as readonly string[])
        assert.ok(!/^on|^style$|html|^src$/i.test(prop), `${tag}.${prop}`);
    assert.equal(canonicalProp("button", "onClick"), null);
    assert.equal(canonicalProp("button", "submit"), null);
    assert.equal(canonicalProp("box", "style"), null);
    assert.equal(canonicalProp("link", "href"), "href");
  });

  void it("fills defaults, and a prop the source sets wins", () => {
    assert.deepEqual(withDefaults("card", { padding: 1 }), {
      gap: 3,
      padding: 1,
      radius: "lg",
      variant: "outline",
      background: "surface",
    });
    assert.deepEqual(withDefaults("text", {}), {});
  });

  void it("marks the elements whose content is literal text", () => {
    assert.deepEqual(
      Object.keys(UI_ELEMENTS).filter((tag) => isRawTag(tag as keyof typeof UI_ELEMENTS)),
      ["code", "escape", "markdown", "math"],
    );
  });

  void it("reads the SPEC prop names of each element", () => {
    assert.equal(canonicalProp("text", "text-align"), "textAlign");
    assert.equal(canonicalProp("text", "align"), null);
    assert.equal(canonicalProp("text", "heading_level"), "headingLevel");
    assert.equal(canonicalProp("title", "headingLevel"), null);
    assert.equal(canonicalProp("spacer", "minSize"), "minSize");
    assert.equal(canonicalProp("spacer", "size"), null);
    assert.equal(canonicalProp("input", "inputType"), "inputType");
    assert.equal(canonicalProp("checkbox", "defaultChecked"), "defaultChecked");
    assert.equal(canonicalProp("grid-item", "rowSpan"), "rowSpan");
    assert.equal(canonicalProp("card", "border"), null);
    // A select draws no placeholder text: in a closed select it would look like a chosen value.
    assert.equal(canonicalProp("select", "placeholder"), null);
  });

  void it("reads the chart props, with bar as the default chart type", () => {
    assert.equal(canonicalTag("Pie-Chart"), "pie-chart");
    assert.equal(canonicalProp("chart", "x-label"), "xLabel");
    assert.equal(canonicalProp("chart", "series"), "series");
    assert.equal(canonicalProp("chart", "color"), null);
    assert.equal(canonicalProp("pie-chart", "y"), "y");
    assert.equal(canonicalProp("pie-chart", "type"), null);
    assert.deepEqual(withDefaults("chart", {}), { type: "bar" });
  });

  void it("starts a control from defaultValue, else value", () => {
    assert.equal(startValue({ value: "a" }), "a");
    assert.equal(startValue({ value: "a", defaultValue: "b" }), "b");
    assert.equal(startValue({}), undefined);
  });
});
