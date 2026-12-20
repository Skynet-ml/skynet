import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";

import {
  CHART_CSP,
  USERCONTENT_CONNECT,
  USERCONTENT_HELLO,
  USERCONTENT_MAX_HEIGHT,
  hasUsercontentWebview,
  isUsercontentHello,
  readUsercontentMessage,
  usercontentBase,
  usercontentUrl,
} from "./usercontent.ts";
import * as host from "../../../../../usercontent/host.mjs";

test("the app and the host page use the same message types", () => {
  assert.equal(USERCONTENT_CONNECT, host.CONNECT);
  assert.equal(USERCONTENT_HELLO, host.HELLO);
  assert.equal(USERCONTENT_MAX_HEIGHT, host.MAX_HEIGHT);
});

test("usercontentUrl gives each conversation a stable hashed subdomain", async () => {
  const url = await usercontentUrl("conv-1", "https://staging.skynetusercontent.com");
  const hash = createHash("sha256").update("skynet-usercontent:conv-1").digest("hex").slice(0, 32);
  assert.equal(url, `https://${hash}.staging.skynetusercontent.com/`);
  assert.equal(await usercontentUrl("conv-1", "https://staging.skynetusercontent.com"), url);
  assert.notEqual(await usercontentUrl("conv-2", "https://staging.skynetusercontent.com"), url);
  assert.doesNotMatch(url, /conv/);
  assert.equal(
    await usercontentUrl("conv-1", "http://localhost:3100"),
    `http://${hash}.localhost:3100/`,
  );
});

test("usercontentBase falls back to the local host page server", () => {
  const saved = process.env.NEXT_PUBLIC_USERCONTENT_BASE;
  delete process.env.NEXT_PUBLIC_USERCONTENT_BASE;
  assert.equal(usercontentBase(), "http://localhost:3100");
  process.env.NEXT_PUBLIC_USERCONTENT_BASE = "https://skynetusercontent.com";
  assert.equal(usercontentBase(), "https://skynetusercontent.com");
  if (saved === undefined) delete process.env.NEXT_PUBLIC_USERCONTENT_BASE;
  else process.env.NEXT_PUBLIC_USERCONTENT_BASE = saved;
});

test("the chart policy turns the network off", () => {
  assert.deepEqual(CHART_CSP, {
    disableNetworkRequests: true,
    connectDomains: [],
    resourceDomains: [],
  });
  assert.match(host.innerCsp(CHART_CSP, "'sha256-x'"), /connect-src 'none'/);
});

test("isUsercontentHello checks the window, the exact origin and the type", () => {
  const frame = {};
  const origin = "https://abc.skynetusercontent.com";
  const hello = { source: frame, origin, data: { type: USERCONTENT_HELLO } };
  assert.equal(isUsercontentHello(hello, frame, origin), true);
  assert.equal(
    isUsercontentHello({ ...hello, origin: "https://evil.example" }, frame, origin),
    false,
  );
  assert.equal(isUsercontentHello({ ...hello, origin: "null" }, frame, origin), false);
  assert.equal(isUsercontentHello({ ...hello, source: {} }, frame, origin), false);
  assert.equal(isUsercontentHello(hello, null, origin), false);
  assert.equal(isUsercontentHello({ ...hello, data: { type: "x" } }, frame, origin), false);
  assert.equal(isUsercontentHello({ ...hello, data: null }, frame, origin), false);
});

test("readUsercontentMessage keeps only this run's checked messages", () => {
  assert.deepEqual(readUsercontentMessage({ type: "ready", id: "r" }, "r"), { type: "ready" });
  assert.equal(readUsercontentMessage({ type: "ready", id: "old" }, "r"), null);
  assert.equal(readUsercontentMessage("ready", "r"), null);
  assert.equal(readUsercontentMessage(null, "r"), null);
  assert.deepEqual(readUsercontentMessage({ type: "height", id: "r", height: 10.1 }, "r"), {
    type: "height",
    height: 11,
  });
  assert.equal(
    (readUsercontentMessage({ type: "height", id: "r", height: 1e9 }, "r") as { height: number })
      .height,
    USERCONTENT_MAX_HEIGHT,
  );
  assert.equal(readUsercontentMessage({ type: "height", id: "r", height: "9" }, "r"), null);
  assert.equal(
    (
      readUsercontentMessage({ type: "error", id: "r", message: "x".repeat(3000) }, "r") as {
        message: string;
      }
    ).message.length,
    2000,
  );
  assert.deepEqual(
    readUsercontentMessage(
      { type: "violation", id: "r", origin: "https://cdn.example.com/a?b" },
      "r",
    ),
    { type: "violation", origin: "https://cdn.example.com" },
  );
  assert.equal(
    readUsercontentMessage({ type: "violation", id: "r", origin: "javascript:alert(1)" }, "r"),
    null,
  );
  assert.equal(readUsercontentMessage({ type: "violation", id: "r", origin: "nope" }, "r"), null);
});

test("hasUsercontentWebview needs the desktop preload's flag", () => {
  assert.equal(hasUsercontentWebview({ skynetDesktop: { usercontentWebview: true } }), true);
  assert.equal(hasUsercontentWebview({ skynetDesktop: { usercontentWebview: "yes" } }), false);
  assert.equal(hasUsercontentWebview({}), false);
  assert.equal(hasUsercontentWebview(null), false);
});
