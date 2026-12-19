import { describe, it } from "node:test";
import assert from "node:assert/strict";

import { canonicalProp, canonicalTag, isRawTag, UI_ELEMENTS, withDefaults } from "./ui-registry.ts";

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
    assert.equal(canonicalProp("box", "style"), null);
    assert.equal(canonicalProp("link", "href"), "href");
  });

  void it("fills defaults, and a prop the source sets wins", () => {
    assert.deepEqual(withDefaults("card", { padding: 1 }), {
      gap: 3,
      padding: 1,
      radius: "lg",
      border: true,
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
});
