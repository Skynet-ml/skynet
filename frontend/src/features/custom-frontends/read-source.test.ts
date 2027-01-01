import assert from "node:assert/strict";
import { test } from "node:test";

import { readSource } from "./read-source.ts";

test("a dev server on this computer needs no warning", () => {
  assert.deepEqual(readSource(" http://localhost:5173 "), {
    source: "http://localhost:5173",
    plainHttp: false,
  });
});

test("plain HTTP to another computer warns", () => {
  assert.equal(readSource("http://192.168.1.4:5173")?.plainHttp, true);
  assert.equal(readSource("https://ui.example.com")?.plainHttp, false);
});

test("a full folder path is a source", () => {
  assert.equal(readSource("/Users/sample/my-ui/dist")?.source, "/Users/sample/my-ui/dist");
  assert.equal(readSource("C:\\my-ui\\dist")?.source, "C:\\my-ui\\dist");
});

test("other text is not a source", () => {
  for (const written of [
    "",
    "my-ui/dist",
    "localhost:5173",
    "file:///x",
    "https://",
    "https://a:b@example.com",
  ])
    assert.equal(readSource(written), null, written);
});
