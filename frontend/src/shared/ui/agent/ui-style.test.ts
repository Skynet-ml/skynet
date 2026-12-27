import { describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  boxStyle,
  clampStyle,
  dividerStyle,
  headingLevel,
  length,
  space,
  textClass,
  truncateClass,
  weightClass,
} from "./ui-style.ts";

void describe("ui style", () => {
  void it("maps spacing steps to rem, clamped to the scale", () => {
    assert.equal(space(2), "0.5rem");
    assert.equal(space(40), "4rem");
    assert.equal(space(-1), "0rem");
    assert.equal(space("2"), "0.5rem");
    assert.equal(space("wide"), undefined);
  });

  void it("accepts only numbers and plain lengths as sizes", () => {
    assert.equal(length(320), "320px");
    assert.equal(length("50%"), "50%");
    assert.equal(length("full"), "100%");
    for (const bad of ["calc(100% - 1px)", "1px;background:url(x)", "var(--x)", "10vw", "-5px"])
      assert.equal(length(bad), undefined, bad);
    assert.equal(length(-1), undefined);
  });

  void it("turns tokens into fixed classes and drops unknown values", () => {
    const { className, style } = boxStyle({
      gap: 2,
      padding: 4,
      align: "center",
      justify: "between",
      radius: "lg",
      background: "url(javascript:x)",
      border: true,
      wrap: true,
      maxWidth: 480,
      aspectRatio: "16/9",
    });
    assert.equal(className, "flex-wrap border border-border rounded-lg overflow-clip");
    assert.deepEqual(style, {
      gap: "0.5rem",
      padding: "1rem",
      alignItems: "center",
      justifyContent: "space-between",
      maxWidth: "480px",
      aspectRatio: "16/9",
    });
  });

  void it("reads quoted numbers and flags as models often write them", () => {
    const { className, style } = boxStyle({ gap: "4", wrap: "true", border: "false", flex: "1" });
    assert.equal(className, "flex-wrap");
    assert.deepEqual(style, { gap: "1rem", flex: "1 1 0%" });
  });

  void it("keeps every box big enough to show what it holds", () => {
    for (const scrollable of [true, false])
      for (const low of [0, "0px", "1rem", "20%", 63])
        assert.deepEqual(
          boxStyle({ scrollable, maxHeight: low, height: low, width: low, maxWidth: low }).style,
          {},
          `${String(low)} ${String(scrollable)}`,
        );
    assert.deepEqual(boxStyle({ scrollable: true, maxHeight: 200, height: "auto" }).style, {
      height: "auto",
      maxHeight: "200px",
    });
    assert.deepEqual(boxStyle({ width: "full", height: "4rem", maxWidth: "50%" }).style, {
      width: "100%",
      height: "min(4rem, 80vh)",
      maxWidth: "50%",
    });
    assert.deepEqual(boxStyle({ width: 600, minWidth: "200%" }).style, {
      width: "min(600px, 100%)",
      minWidth: "min(200%, 100%)",
    });
    assert.deepEqual(boxStyle({ minHeight: "99999px" }).style, { minHeight: "min(99999px, 80vh)" });
    assert.deepEqual(boxStyle({ width: "40ch", maxWidth: "8ch", height: "10ch" }).style, {
      width: "min(40ch, 100%)",
      maxWidth: "8ch",
      height: "min(10ch, 80vh)",
    });
    assert.deepEqual(boxStyle({ width: "7ch", maxHeight: "7ch" }).style, {});
    assert.deepEqual(boxStyle({ scrollable: true, aspectRatio: "1/1" }).style, {});
    for (const ratio of ["100/1", "1/100", 0, 5, "0/0"])
      assert.deepEqual(boxStyle({ aspectRatio: ratio }).style, {}, String(ratio));
    assert.deepEqual(boxStyle({ aspectRatio: 2 }).style, { aspectRatio: "2" });
    assert.deepEqual(boxStyle({ flex: 0 }).style, {});
  });

  void it("styles text from color or the old tone, size, weight and alignment", () => {
    assert.equal(
      textClass({ tone: "danger", size: "lg", weight: "bold", textAlign: "end" }),
      "text-destructive text-base font-bold text-end",
    );
    // Text alignment has its own prop name; align is a box prop.
    assert.equal(textClass({ align: "end" }), "");
    assert.equal(textClass({ color: "secondary", tone: "danger" }), "text-muted-foreground");
    assert.equal(textClass({ color: "red; x" }), "");
  });

  void it("clamps text only to a sane line count", () => {
    assert.equal(clampStyle(2)?.WebkitLineClamp, 2);
    assert.equal(clampStyle(0), undefined);
    assert.equal(clampStyle("2")?.WebkitLineClamp, 2);
    assert.equal(clampStyle("all"), undefined);
  });

  void it("sizes a text from its heading level when it sets no size", () => {
    assert.equal(textClass({ headingLevel: 1 }), "text-lg");
    assert.equal(textClass({ headingLevel: 6 }), textClass({ headingLevel: 4 }));
    assert.equal(textClass({ headingLevel: 2, size: "xs" }), textClass({ size: "xs" }));
    assert.equal(headingLevel(3), 3);
    assert.equal(headingLevel("2"), 2);
    for (const bad of [0, 7, 1.5, "h1", true]) assert.equal(headingLevel(bad), undefined);
  });

  void it("adds the text marks, and strong is semibold only without a weight", () => {
    assert.equal(
      textClass({ italic: true, underline: true, lineThrough: true, tabularNums: true }),
      "italic underline line-through tabular-nums",
    );
    assert.equal(textClass({ strong: true }), "font-semibold");
    assert.equal(textClass({ strong: true, weight: "light" }), "font-light");
    assert.equal(textClass({ italic: "false" }), "");
    assert.equal(truncateClass(true), "truncate whitespace-nowrap");
    assert.equal(truncateClass(undefined), undefined);
  });

  void it("maps a bold weight to a literal font class, else semibold", () => {
    assert.equal(weightClass("bold"), "font-bold");
    assert.equal(weightClass("light"), "font-light");
    assert.equal(weightClass(undefined), "font-semibold");
    for (const bad of ["black", "toString", 700]) assert.equal(weightClass(bad), "font-semibold");
  });

  void it("draws a divider in a known color, 1 to 4 px thick, with spacing from the scale", () => {
    assert.deepEqual(dividerStyle({}), {
      className: "border-border",
      style: { borderTopWidth: "1px", marginBlock: "0.25rem" },
    });
    assert.deepEqual(dividerStyle({ color: "danger", size: 9, spacing: 4 }), {
      className: "border-destructive",
      style: { borderTopWidth: "4px", marginBlock: "1rem" },
    });
    assert.equal(dividerStyle({ color: "red; x" }).className, "border-border");
  });

  void it("sets the row and column gaps apart, and clips on request", () => {
    const { className, style } = boxStyle({ rowGap: 1, columnGap: 3, clip: true });
    assert.deepEqual(style, { rowGap: "0.25rem", columnGap: "0.75rem" });
    assert.match(className, /overflow-clip/);
  });
});
