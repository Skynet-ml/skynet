import assert from "node:assert/strict";
import { it } from "node:test";

import { addTokens, languageHints, toPcm16 } from "./live-transcription.ts";

void it("appends final tokens and replaces the last guess", () => {
  const first = addTokens({ final: "", partial: "" }, [
    { text: "Hel", is_final: true },
    { text: "lo wor", is_final: false },
  ]);
  assert.deepEqual(first, { final: "Hel", partial: "lo wor" });
  const next = addTokens(first, [
    { text: "lo", is_final: true },
    { text: "<end>", is_final: true },
    { text: " world", is_final: false },
  ]);
  assert.deepEqual(next, { final: "Hello", partial: " world" });
});

void it("writes little-endian 16-bit samples and clips loud ones", () => {
  const view = new DataView(toPcm16(new Float32Array([0, 1, -1, 2, 0.5])));
  const read = [0, 1, 2, 3, 4].map((i) => view.getInt16(i * 2, true));
  assert.deepEqual(read, [0, 32767, -32767, 32767, 16384]);
});

void it("asks only for languages the speech model knows, once each", () => {
  assert.deepEqual(languageHints(["he", "en-US", "en", "yue", "iw-IL", "xx"]), ["he", "en", "zh"]);
});
