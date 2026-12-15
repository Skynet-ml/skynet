/** Tests for Sentry privacy filters and trace sampling. */

import assert from "node:assert/strict";
import test from "node:test";

import {
  replayAllowedForUrl,
  scrubReplayEvent,
  scrubReplayRecordingEvent,
  scrubSentryBreadcrumb,
  scrubSentryEvent,
  scrubSentryTransaction,
  sentryTraceSampleRate,
} from "./sentry-privacy.ts";

test("scrubSentryEvent removes identity, secrets, and URL queries", () => {
  const event = {
    user: { email: "alice@example.com" },
    request: {
      url: "https://skynetml.com/submit?token=secret#fragment",
      headers: { authorization: "secret" },
      cookies: { session: "secret" },
      data: { prompt: "private" },
    },
  };

  assert.deepEqual(scrubSentryEvent(event), {
    user: undefined,
    request: {
      url: "https://skynetml.com/submit",
      headers: undefined,
      cookies: undefined,
      data: undefined,
    },
  });
});

test("sentryTraceSampleRate accepts bounded values and defaults invalid input", () => {
  assert.equal(sentryTraceSampleRate("0"), 0);
  assert.equal(sentryTraceSampleRate("0.25"), 0.25);
  assert.equal(sentryTraceSampleRate("1"), 1);
  assert.equal(sentryTraceSampleRate("2"), 0.05);
  assert.equal(sentryTraceSampleRate("nope"), 0.05);
});

test("scrubSentryBreadcrumb removes queries and fragments from breadcrumb URLs", () => {
  const navigation = {
    category: "navigation",
    data: {
      from: "/?settings=connectors&mcp=authorized&connection=c1#handle=h-secret",
      to: "/?settings=connectors",
    },
  };
  assert.deepEqual(scrubSentryBreadcrumb(navigation), {
    category: "navigation",
    data: { from: "/", to: "/" },
  });

  const fetchCrumb = {
    category: "fetch",
    data: { url: "https://api.skynetml.com/mcp/connections?x=1#handle=h", status_code: 200 },
  };
  assert.deepEqual(scrubSentryBreadcrumb(fetchCrumb).data, {
    url: "https://api.skynetml.com/mcp/connections",
    status_code: 200,
  });

  assert.deepEqual(scrubSentryBreadcrumb({ category: "ui.click" }), { category: "ui.click" });
});

test("scrubSentryTransaction removes queries and fragments from the name, spans and trace", () => {
  const event = {
    user: { id: "u1" },
    transaction: "/?settings=connectors#handle=h-secret",
    request: { url: "https://skynetml.com/?mcp=authorized#handle=h-secret" },
    spans: [
      {
        description: "GET https://api.skynetml.com/mcp/connections?x=1",
        data: {
          "http.url": "https://api.skynetml.com/mcp/connections?x=1",
          "url.full": "https://api.skynetml.com/a?b=c#handle=h-secret",
          "http.query": "?x=1",
          "url.fragment": "handle=h-secret",
          "http.method": "GET",
        },
      },
      { description: "/settings" },
    ],
    breadcrumbs: [{ data: { from: "/?a=1#handle=h-secret", to: "/" } }],
    contexts: { trace: { data: { url: "https://skynetml.com/?x#handle=h-secret" } } },
  };

  const scrubbed = scrubSentryTransaction(event);
  assert.equal(scrubbed.user, undefined);
  assert.equal(scrubbed.transaction, "/");
  assert.equal(scrubbed.request.url, "https://skynetml.com/");
  assert.equal(scrubbed.spans[0]!.description, "GET https://api.skynetml.com/mcp/connections");
  assert.deepEqual(scrubbed.spans[0]!.data, {
    "http.url": "https://api.skynetml.com/mcp/connections",
    "url.full": "https://api.skynetml.com/a",
    "http.method": "GET",
  });
  assert.equal(scrubbed.spans[1]!.description, "/settings");
  assert.deepEqual(scrubbed.breadcrumbs[0]!.data, { from: "/", to: "/" });
  assert.deepEqual(scrubbed.contexts.trace.data, { url: "https://skynetml.com/" });
  assert.doesNotMatch(JSON.stringify(scrubbed), /h-secret/);
});

test("scrubReplayRecordingEvent removes queries and fragments from replay spans and breadcrumbs", () => {
  const span = {
    type: 5,
    timestamp: 1,
    data: {
      tag: "performanceSpan",
      payload: {
        op: "navigation.push",
        description: "https://skynetml.com/?mcp=authorized#handle=h-secret",
        data: { url: "https://skynetml.com/?x=1" },
      },
    },
  };
  assert.equal(scrubReplayRecordingEvent(span).data.payload.description, "https://skynetml.com/");
  assert.deepEqual(span.data.payload.data, { url: "https://skynetml.com/" });

  const crumb = {
    type: 5,
    timestamp: 1,
    data: {
      tag: "breadcrumb",
      payload: { category: "navigation", data: { from: "/#handle=h-secret", to: "/?a=b" } },
    },
  };
  assert.deepEqual(scrubReplayRecordingEvent(crumb).data.payload.data, { from: "/", to: "/" });

  const other = { type: 3, timestamp: 1, data: { source: 1 } };
  assert.deepEqual(scrubReplayRecordingEvent(other), {
    type: 3,
    timestamp: 1,
    data: { source: 1 },
  });
});

test("replayAllowedForUrl turns Replay off for a page load with a sign-in handle", () => {
  assert.equal(replayAllowedForUrl(""), true);
  assert.equal(replayAllowedForUrl("#section"), true);
  assert.equal(replayAllowedForUrl("#handle=h-secret"), false);
  assert.equal(replayAllowedForUrl("#a=1&handle=h-secret"), false);
  assert.equal(
    replayAllowedForUrl("#oauth_flow=connector:github&oauth_state=s-secret&oauth_code=c-secret"),
    false,
  );
});

test("scrubSentryTransaction removes the query and fragment from a navigation span's previous URL", () => {
  const event = {
    spans: [
      {
        description: "/",
        data: { previous: "/settings?q=1#handle=h-secret", "sentry.op": "navigation" },
      },
    ],
  };
  assert.deepEqual(scrubSentryTransaction(event).spans[0]!.data, {
    previous: "/settings",
    "sentry.op": "navigation",
  });
});

test("scrubReplayEvent removes queries and fragments from replay_event URLs and the request", () => {
  const replay = {
    type: "replay_event",
    urls: ["https://skynetml.com/?q=1", "https://skynetml.com/settings#handle=h-secret"],
    request: { url: "https://skynetml.com/?mcp=authorized#handle=h-secret", headers: { a: "b" } },
  };
  const scrubbed = scrubReplayEvent(replay);
  assert.deepEqual(scrubbed.urls, ["https://skynetml.com/", "https://skynetml.com/settings"]);
  assert.equal(scrubbed.request.url, "https://skynetml.com/");
  assert.equal(scrubbed.request.headers, undefined);
  assert.doesNotMatch(JSON.stringify(scrubbed), /h-secret|q=1/);

  const error = { type: undefined, urls: ["https://skynetml.com/?q=1"] };
  assert.deepEqual(scrubReplayEvent(error).urls, ["https://skynetml.com/?q=1"]);
});
