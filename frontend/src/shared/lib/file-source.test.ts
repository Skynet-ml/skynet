import assert from "node:assert/strict";
import { test } from "node:test";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { FILE_BYTES_MAX, FileReadError, rawFilePath, readBytes } from "./file-source.ts";

const reason = (want: string) => (err: unknown) =>
  err instanceof FileReadError && err.reason === want;

test("each source reads from its own route, with the path escaped", () => {
  assert.equal(
    rawFilePath({ kind: "local", folder: "/Users/d/a b" }, "x&y.bin"),
    "/connectors/local/raw?path=%2FUsers%2Fd%2Fa+b&file=x%26y.bin",
  );
  assert.equal(
    rawFilePath({ kind: "host", host: "gitlab", repository: "o/r", ref: "main" }, "a.png"),
    "/connectors/gitlab/raw?repo=o%2Fr&ref=main&path=a.png",
  );
});

test("a read reports its progress and gives the exact bytes", async () => {
  const body = new ReadableStream({
    start(c) {
      c.enqueue(new Uint8Array([1, 2]));
      c.enqueue(new Uint8Array([0, 255]));
      c.close();
    },
  });
  const seen: Array<number | null> = [];
  const bytes = await readBytes(new Response(body, { headers: { "content-length": "4" } }), (p) =>
    seen.push(p),
  );
  assert.deepEqual([...bytes], [1, 2, 0, 255]);
  assert.deepEqual(seen, [50, 100]);
});

test("a file over the limit stops, by its stated size or by its real one", async () => {
  await assert.rejects(readBytes(new Response(null, { status: 413 })), reason("too_large"));
  await assert.rejects(
    readBytes(new Response("x", { headers: { "content-length": String(FILE_BYTES_MAX + 1) } })),
    reason("too_large"),
  );
  let sent = 0;
  let cancelled = false;
  const endless = new ReadableStream({
    pull(c) {
      sent += 1;
      c.enqueue(new Uint8Array(1024 * 1024));
    },
    cancel() {
      cancelled = true;
    },
  });
  await assert.rejects(readBytes(new Response(endless)), reason("too_large"));
  assert.ok(cancelled && sent < 30, `${sent} chunks`);
});

test("a refused read fails", async () => {
  await assert.rejects(readBytes(new Response("", { status: 404 })), reason("failed"));
});
