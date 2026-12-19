import { describe, it } from "node:test";
import assert from "node:assert/strict";

import { boxStyle, clampStyle, length, space, textClass } from "./ui-style.ts";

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
    assert.deepEqual(boxStyle({ scrollable: true, aspectRatio: "1/1" }).style, {});
    for (const ratio of ["100/1", "1/100", 0, 5, "0/0"])
      assert.deepEqual(boxStyle({ aspectRatio: ratio }).style, {}, String(ratio));
    assert.deepEqual(boxStyle({ aspectRatio: 2 }).style, { aspectRatio: "2" });
    assert.deepEqual(boxStyle({ flex: 0 }).style, {});
  });

  void it("styles text from color or the old tone, size, weight and alignment", () => {
    assert.equal(
      textClass({ tone: "danger", size: "lg", weight: "bold", align: "end" }),
      "text-destructive text-base font-bold text-end",
    );
    assert.equal(textClass({ color: "secondary", tone: "danger" }), "text-muted-foreground");
    assert.equal(textClass({ color: "red; x" }), "");
  });

  void it("clamps text only to a sane line count", () => {
    assert.equal(clampStyle(2)?.WebkitLineClamp, 2);
    assert.equal(clampStyle(0), undefined);
    assert.equal(clampStyle("2")?.WebkitLineClamp, 2);
    assert.equal(clampStyle("all"), undefined);
  });
});
