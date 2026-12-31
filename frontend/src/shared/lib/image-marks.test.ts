import assert from "node:assert/strict";
import { test } from "node:test";

import { arrowPath, labelDirection, markAt, markedFile, strokePath, type Mark } from "./image-marks.ts";

test("one point draws a dot, and a short arrow is no arrow", () => {
  assert.equal(strokePath([]), "");
  assert.equal(strokePath([{ x: 1, y: 2 }]), "M 1 2 l 0.01 0");
  assert.equal(strokePath([{ x: 1, y: 2 }, { x: 3, y: 4 }]), "M 1 2 L 3 4");
  assert.equal(arrowPath({ x: 0, y: 0 }, { x: 2, y: 0 }, 4), null);
  assert.match(arrowPath({ x: 0, y: 0 }, { x: 50, y: 0 }, 4)!, /^M 0 0 L 50 0 M /);
});

test("the eraser takes the newest mark under the point", () => {
  const line = (id: number): Mark => ({
    id,
    kind: "draw",
    color: "#ef4444",
    width: 4,
    path: "",
    points: [{ x: 0, y: 0 }, { x: 100, y: 0 }],
  });
  const text: Mark = { id: 3, kind: "text", color: "#fff", size: 20, text: "Hi", at: { x: 10, y: 60 } };
  const marks = [line(1), line(2), text];
  assert.equal(markAt(marks, { x: 50, y: 6 })?.id, 2);
  assert.equal(markAt(marks, { x: 20, y: 65 })?.id, 3);
  assert.equal(markAt(marks, { x: 50, y: 30 }), null);
});

test("a label follows its first letter, and a picture keeps JPEG or WebP", () => {
  assert.equal(labelDirection("12 \u05e9\u05dc\u05d5\u05dd"), "rtl");
  assert.equal(labelDirection("ok \u05e9"), "ltr");
  assert.deepEqual(markedFile("a.b.JPG"), { name: "a.b.JPG", type: "image/jpeg" });
  assert.deepEqual(markedFile("a.webp"), { name: "a.webp", type: "image/webp" });
  assert.deepEqual(markedFile("a.gif"), { name: "a.png", type: "image/png" });
  assert.deepEqual(markedFile("shot"), { name: "shot.png", type: "image/png" });
});
