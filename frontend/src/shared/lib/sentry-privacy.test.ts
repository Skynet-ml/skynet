/** Tests for Sentry privacy filters and trace sampling. */

import assert from "node:assert/strict";
import test from "node:test";

import {
  handleRouterTransitionStart,
  replayAllowedForUrl,
  scrubReplayEvent,
  scrubReplayRecordingEvent,
  scrubSentryBreadcrumb,
  scrubSentryEvent,
  scrubSentrySpan,
  scrubSentryTransaction,
  sentryTraceSampleRate,
  stopReplayForUrl,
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
      query_string: undefined,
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
  assert.equal(replayAllowedForUrl("https://skynetml.com/"), true);
  assert.equal(replayAllowedForUrl("https://skynetml.com/#section"), true);
  assert.equal(replayAllowedForUrl("/#handle=h-secret"), false);
  assert.equal(replayAllowedForUrl("/#a=1&handle=h-secret"), false);
  assert.equal(
    replayAllowedForUrl("/#oauth_flow=connector:github&oauth_state=s-secret&oauth_code=c-secret"),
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

test("scrubSentryEvent replaces a share token in the request URL and the transaction", () => {
  const event = {
    transaction: "/chat/share/tok-secret",
    request: { url: "https://skynetml.com/share/tok-secret?x=1#y" },
  };
  const scrubbed = scrubSentryEvent(event);
  assert.equal(scrubbed.request.url, "https://skynetml.com/share/[token]");
  assert.equal(scrubbed.transaction, "/chat/share/[token]");
});

test("scrubSentryTransaction replaces share tokens in the name, spans, breadcrumbs and trace", () => {
  const event = {
    transaction: "/datasets/share/tok-secret",
    request: { url: "https://skynetml.com/artifacts/share/tok-secret/view" },
    spans: [
      {
        description: "GET https://api.skynetml.com/share/tok-secret?x=1",
        data: {
          "http.url": "https://api.skynetml.com/chat/share/tok-secret",
          "http.target": "/share/tok-secret",
          previous: "/share/tok-secret",
        },
      },
      { description: "/share/[token]" },
    ],
    breadcrumbs: [{ data: { from: "/share/tok-secret#a=b", to: "/chat/share/tok-secret" } }],
    contexts: { trace: { data: { url: "https://skynetml.com/share/tok-secret" } } },
  };
  const scrubbed = scrubSentryTransaction(event);
  assert.equal(scrubbed.transaction, "/datasets/share/[token]");
  assert.equal(scrubbed.request.url, "https://skynetml.com/artifacts/share/[token]/view");
  assert.equal(scrubbed.spans[0]!.description, "GET https://api.skynetml.com/share/[token]");
  assert.deepEqual(scrubbed.spans[0]!.data, {
    "http.url": "https://api.skynetml.com/chat/share/[token]",
    "http.target": "/share/[token]",
    previous: "/share/[token]",
  });
  assert.equal(scrubbed.spans[1]!.description, "/share/[token]");
  assert.deepEqual(scrubbed.breadcrumbs[0]!.data, {
    from: "/share/[token]",
    to: "/chat/share/[token]",
  });
  assert.doesNotMatch(JSON.stringify(scrubbed), /tok-secret/);
});

test("scrubSentryBreadcrumb replaces a share token in a navigation breadcrumb", () => {
  const crumb = { category: "navigation", data: { from: "/", to: "/share/tok-secret" } };
  assert.deepEqual(scrubSentryBreadcrumb(crumb).data, { from: "/", to: "/share/[token]" });
});

test("scrubSentryEvent keeps paths that only contain 'share' in another segment", () => {
  const event = { request: { url: "https://skynetml.com/shared/abc" } };
  assert.equal(scrubSentryEvent(event).request.url, "https://skynetml.com/shared/abc");
});

test("scrubReplay events replace share tokens in URLs and recording spans", () => {
  const replay = { type: "replay_event", urls: ["https://skynetml.com/share/tok-secret"] };
  assert.deepEqual(scrubReplayEvent(replay).urls, ["https://skynetml.com/share/[token]"]);

  const span = {
    data: {
      tag: "performanceSpan",
      payload: { description: "https://skynetml.com/chat/share/tok-secret", data: {} },
    },
  };
  assert.equal(
    scrubReplayRecordingEvent(span).data.payload.description,
    "https://skynetml.com/chat/share/[token]",
  );
});

test("replayAllowedForUrl turns Replay off on a share page or a URL that holds a share path", () => {
  assert.equal(replayAllowedForUrl("https://skynetml.com/shared"), true);
  assert.equal(replayAllowedForUrl("https://skynetml.com/share/tok-secret"), false);
  assert.equal(replayAllowedForUrl("/chat/share/tok-secret"), false);
  assert.equal(replayAllowedForUrl("/datasets/share/tok-secret#section"), false);
  assert.equal(replayAllowedForUrl("/login?next=/share/tok-secret"), false);
  assert.equal(replayAllowedForUrl("/login?next=%2Fchat%2Fshare%2Ftok-secret"), false);
  assert.equal(replayAllowedForUrl("/login?next=%E0%A4%A"), true);
});

test("stopReplayForUrl stops Replay only on a route change into a disallowed URL", () => {
  let stops = 0;
  const replay = {
    stop: async () => {
      stops += 1;
    },
  };
  stopReplayForUrl("/settings", replay);
  assert.equal(stops, 0);
  stopReplayForUrl("/share/tok-secret", replay);
  assert.equal(stops, 1);
  stopReplayForUrl("/share/tok-secret", undefined);
});

test("scrubSentryEvent replaces share tokens in tags, contexts, extra, exceptions and breadcrumbs", () => {
  const event = {
    tags: { url: "https://skynetml.com/share/tok-secret", level: 1 },
    contexts: {
      page: { href: "/chat/share/tok-secret", nested: { path: ["/share/tok-secret"] } },
      trace: { data: { "url.path": "/share/tok-secret" } },
    },
    extra: { from: "/datasets/share/tok-secret" },
    exception: {
      values: [
        {
          value: "Failed to load /share/tok-secret",
          stacktrace: { frames: [{ filename: "/usr/share/app/x.js" }] },
        },
      ],
    },
    breadcrumbs: [{ message: "GET /share/tok-secret", data: { "http.path": "/share/tok-secret" } }],
  };
  const scrubbed = scrubSentryEvent(event);
  assert.doesNotMatch(JSON.stringify(scrubbed), /tok-secret/);
  assert.equal(scrubbed.tags.url, "https://skynetml.com/share/[token]");
  assert.equal(scrubbed.tags.level, 1);
  assert.equal(scrubbed.exception.values[0]!.value, "Failed to load /share/[token]");
  assert.equal(scrubbed.exception.values[0]!.stacktrace.frames[0]!.filename, "/usr/share/app/x.js");
});

test("scrubSentryTransaction replaces share tokens under any span data key", () => {
  const event = {
    spans: [
      {
        description: "GET /api",
        data: {
          "url.path": "/share/tok-secret?x=1",
          "http.path": "/chat/share/tok-secret",
          "next.route": "/share/tok-secret",
        },
      },
    ],
  };
  const scrubbed = scrubSentryTransaction(event);
  assert.deepEqual(scrubbed.spans[0]!.data, {
    "url.path": "/share/[token]",
    "http.path": "/chat/share/[token]",
    "next.route": "/share/[token]",
  });
});

test("scrubSentryBreadcrumb replaces share tokens in the message and any data key", () => {
  const crumb = {
    category: "console",
    message: "open /share/tok-secret",
    data: { arguments: ["/share/tok-secret"] },
  };
  const scrubbed = scrubSentryBreadcrumb(crumb);
  assert.doesNotMatch(JSON.stringify(scrubbed), /tok-secret/);
});

test("scrubSentryEvent removes the server request query string", () => {
  const event = {
    request: {
      url: "https://skynetml.com/login",
      query_string: "callbackUrl=%2Fshare%2Ftok-secret",
    },
  };
  const scrubbed = scrubSentryEvent(event);
  assert.equal(scrubbed.request.query_string, undefined);
  assert.doesNotMatch(JSON.stringify(scrubbed), /tok-secret/);
});

test("replayAllowedForUrl turns Replay off when the query has a shareToken key", () => {
  assert.equal(replayAllowedForUrl("/submit?clone=o1&shareToken=tok-secret"), false);
  assert.equal(replayAllowedForUrl("/submit?sharetoken=tok-secret"), false);
  assert.equal(replayAllowedForUrl("/submit?clone=o1"), true);

  const crumb = { message: "push /submit?clone=o1&shareToken=tok-secret&x=1" };
  assert.equal(
    scrubSentryBreadcrumb(crumb).message,
    "push /submit?clone=o1&shareToken=[token]&x=1",
  );
});

test("share token scrub keeps the punctuation around the token", () => {
  const crumb = { message: 'load "/share/tok-secret", 500 [/chat/share/tok-2] (/share/tok-3)' };
  assert.equal(
    scrubSentryBreadcrumb(crumb).message,
    'load "/share/[token]", 500 [/chat/share/[token]] (/share/[token])',
  );
});

test("share token scrub replaces the percent-encoded form", () => {
  const event = {
    tags: { next: "/login?callbackUrl=%2Fshare%2Ftok-secret" },
    extra: { next: "callbackUrl=%2fchat%2fshare%2ftok-secret&x=1" },
    breadcrumbs: [{ message: "redirect to /login?next=%2Fdatasets%2Fshare%2Ftok-secret" }],
    exception: { values: [{ value: "bad https%3A%2F%2Fskynetml.com%2Fshare%2Ftok-secret" }] },
  };
  const scrubbed = scrubSentryEvent(event);
  assert.doesNotMatch(JSON.stringify(scrubbed), /tok-secret/);
  assert.equal(scrubbed.tags.next, "/login?callbackUrl=%2Fshare%2F[token]");
  assert.equal(scrubbed.extra.next, "callbackUrl=%2fchat%2fshare%2f[token]&x=1");
});

test("share token scrub keeps OS paths that contain a share directory", () => {
  const event = {
    tags: { tz: "/usr/share/zoneinfo/UTC" },
    breadcrumbs: [{ message: "read /usr/local/share/fonts/a.ttf" }],
    exception: {
      values: [{ value: "ENOENT: open '/usr/share/zoneinfo/Asia/Jerusalem'" }],
    },
  };
  const scrubbed = scrubSentryEvent(event);
  assert.equal(scrubbed.tags.tz, "/usr/share/zoneinfo/UTC");
  assert.equal(scrubbed.breadcrumbs[0]!.message, "read /usr/local/share/fonts/a.ttf");
  assert.equal(
    scrubbed.exception.values[0]!.value,
    "ENOENT: open '/usr/share/zoneinfo/Asia/Jerusalem'",
  );
});

test("scrubSentryEvent replaces share tokens in web stack frames, the message and the log entry", () => {
  const event = {
    message: "Failed /share/tok-secret",
    logentry: { message: "Failed %s", params: ["/chat/share/tok-secret"] },
    exception: {
      values: [
        {
          value: "x",
          stacktrace: {
            frames: [
              {
                filename: "https://skynetml.com/share/tok-secret?x=1",
                abs_path: "https://skynetml.com/share/tok-secret",
              },
              { filename: "/usr/share/app/x.js", abs_path: "/usr/share/app/x.js" },
              { filename: "app:///share/tok-keep.js" },
            ],
          },
        },
      ],
    },
  };
  const scrubbed = scrubSentryEvent(event);
  const frames = scrubbed.exception.values[0]!.stacktrace.frames;
  assert.equal(frames[0]!.filename, "https://skynetml.com/share/[token]");
  assert.equal(frames[0]!.abs_path, "https://skynetml.com/share/[token]");
  assert.deepEqual(frames[1], { filename: "/usr/share/app/x.js", abs_path: "/usr/share/app/x.js" });
  assert.equal(frames[2]!.filename, "app:///share/tok-keep.js");
  assert.equal(scrubbed.message, "Failed /share/[token]");
  assert.deepEqual(scrubbed.logentry.params, ["/chat/share/[token]"]);
  assert.doesNotMatch(JSON.stringify(scrubbed), /tok-secret/);
});

test("share token scrub runs in linear time on long strings", () => {
  const letters = "a".repeat(200_000);
  for (const message of [
    letters,
    `%3A%2F%2F${letters}`,
    `http://${letters}`,
    `http://${letters}/share/tok-secret`,
    "/".repeat(200_000),
    "%2F".repeat(70_000),
  ]) {
    const started = performance.now();
    scrubSentryBreadcrumb({ message });
    assert.ok(performance.now() - started < 200, `slow on ${message.slice(0, 12)}`);
  }
});

test("scrubSentryBreadcrumb does not change caller-owned objects", () => {
  const owned = { url: "/share/tok-secret", nested: { list: ["/chat/share/tok-secret"] } };
  const frozen = Object.freeze({ url: "/share/tok-secret" });
  const cyclic: Record<string, unknown> = { url: "/share/tok-secret" };
  cyclic.self = cyclic;
  const crumb = {
    category: "console",
    data: { arguments: [owned, frozen, cyclic], url: "/share/tok-secret?x=1" },
  };
  const originalData = crumb.data;
  const scrubbed = scrubSentryBreadcrumb(crumb);
  assert.equal(owned.url, "/share/tok-secret");
  assert.deepEqual(owned.nested.list, ["/chat/share/tok-secret"]);
  assert.equal(frozen.url, "/share/tok-secret");
  assert.equal(cyclic.url, "/share/tok-secret");
  assert.equal(originalData.url, "/share/tok-secret?x=1");
  const args = scrubbed.data.arguments as Array<Record<string, unknown>>;
  assert.equal(args[0]!.url, "/share/[token]");
  assert.deepEqual((args[0]!.nested as { list: string[] }).list, ["/chat/share/[token]"]);
  assert.equal(args[1]!.url, "/share/[token]");
  assert.equal(args[2]!.url, "/share/[token]");
  assert.equal(scrubbed.data.url, "/share/[token]");
});

test("encoded shareToken values are scrubbed and turn Replay off", () => {
  const once = "/login?callbackUrl=https%3A%2F%2Fh%2Fsubmit%3Fclone%3Do1%26shareToken%3Dtok-secret";
  const twice = "/login?callbackUrl=https%253A%252F%252Fh%252Fsubmit%253FshareToken%253Dtok-secret";
  assert.equal(replayAllowedForUrl(once), false);
  assert.equal(replayAllowedForUrl(twice), false);
  assert.equal(
    scrubSentryBreadcrumb({ message: once }).message,
    "/login?callbackUrl=https%3A%2F%2Fh%2Fsubmit%3Fclone%3Do1%26shareToken%3D[token]",
  );
  assert.equal(
    scrubSentryBreadcrumb({ message: twice }).message,
    "/login?callbackUrl=https%253A%252F%252Fh%252Fsubmit%253FshareToken%253D[token]",
  );
});

test("share token scrub covers JSON escapes, double slashes, bare hosts and double encoding", () => {
  const cases: Array<[string, string]> = [
    ['{"url":"https:\\/\\/h\\/share\\/tok-secret"}', '{"url":"https:\\/\\/h\\/share\\/[token]"}'],
    ["https://h//share/tok-secret", "https://h//share/[token]"],
    ["see skynetml.com/share/tok-secret now", "see skynetml.com/share/[token] now"],
    ["localhost:3000/chat/share/tok-secret", "localhost:3000/chat/share/[token]"],
    ["next=%252Fshare%252Ftok-secret", "next=%252Fshare%252F[token]"],
  ];
  for (const [input, expected] of cases) {
    assert.equal(scrubSentryBreadcrumb({ message: input }).message, expected);
  }
  assert.equal(replayAllowedForUrl("//share/tok-secret"), false);
  assert.equal(replayAllowedForUrl("/x?next=%252Fshare%252Ftok-secret"), false);
  assert.equal(replayAllowedForUrl("/x?u=skynetml.com%2Fshare%2Ftok-secret"), false);
  assert.equal(replayAllowedForUrl("/x?j=%5C%2Fshare%5C%2Ftok-secret"), false);
});

test("share token scrub does not treat a closing parenthesis as a path start", () => {
  const message = "at src/app/(public)/share/ShareView.tsx:10";
  assert.equal(scrubSentryBreadcrumb({ message }).message, message);
});

test("handleRouterTransitionStart stops Replay before it traces a share route change", () => {
  const calls: string[] = [];
  const sentry = {
    getReplay: () => ({
      stop: async () => {
        calls.push("stop");
      },
    }),
    captureRouterTransitionStart: (href: string, type: string) => {
      calls.push(`capture ${href} ${type}`);
    },
  };
  handleRouterTransitionStart("/settings", "push", sentry);
  handleRouterTransitionStart("/share/tok-secret", "traverse", sentry);
  assert.deepEqual(calls, ["capture /settings push", "stop", "capture /share/tok-secret traverse"]);
});

test("scrubReplayRecordingEvent scrubs a share token deep inside a console argument", () => {
  const argument = { items: [{ share: { x: { path: "/chat/share/tok-secret" } } }] };
  const crumb = {
    type: 5,
    timestamp: 1,
    data: { tag: "breadcrumb", payload: { category: "console", data: { arguments: [argument] } } },
  };
  const scrubbed = scrubReplayRecordingEvent(crumb);
  assert.doesNotMatch(JSON.stringify(scrubbed), /tok-secret/);
  assert.equal(argument.items[0]!.share.x.path, "/chat/share/tok-secret");
});

test("share token scrub accepts any URL authority before the share path", () => {
  for (const host of ["http://[::1]:3000", "http://my_host", "https://user@h_1.local:8443"]) {
    assert.equal(
      scrubSentryBreadcrumb({ message: `GET ${host}/share/tok-secret` }).message,
      `GET ${host}/share/[token]`,
    );
  }
  const letters = "a".repeat(200_000);
  for (const message of [`http://${letters}/share/tok`, `http://[${letters}/share/tok`]) {
    const started = performance.now();
    scrubSentryBreadcrumb({ message });
    assert.ok(performance.now() - started < 200);
  }
});

test("share token scrub copies class instances and URL objects that hold a token", () => {
  class Payload {
    path = "/share/tok-secret";
    keep = 1;
  }
  const payload = new Payload();
  const link = new URL("https://skynetml.com/share/tok-secret");
  const date = new Date(0);
  const crumb = { category: "console", data: { arguments: [payload, link, date] } };
  const args = scrubSentryBreadcrumb(crumb).data.arguments as unknown[];
  assert.deepEqual(args[0], { path: "/share/[token]", keep: 1 });
  assert.equal(args[1], "https://skynetml.com/share/[token]");
  assert.equal(args[2], date);
  assert.equal(payload.path, "/share/tok-secret");
  assert.equal(link.href, "https://skynetml.com/share/tok-secret");
  const plainUrl = new URL("https://skynetml.com/settings");
  const same = scrubSentryBreadcrumb({ data: { arguments: [plainUrl] } }).data
    .arguments as unknown[];
  assert.equal(same[0], plainUrl);
});

test("replayAllowedForUrl sees share paths hidden by tabs, new lines and backslashes", () => {
  assert.equal(replayAllowedForUrl("/sh\tare/tok-secret"), false);
  assert.equal(replayAllowedForUrl("\\share\\tok-secret"), false);
  assert.equal(replayAllowedForUrl("/share\n/tok-secret"), false);
  assert.equal(replayAllowedForUrl("/x?next=%2Fsh%09are%2Ftok-secret"), false);
  assert.equal(replayAllowedForUrl("/submit?share%0AToken=tok-secret"), false);
  assert.equal(replayAllowedForUrl("/settings\\profile"), true);
});

test("share token scrub copies an Error or a CustomEvent that holds a token", () => {
  const error = new Error("load /share/tok-secret") as Error & { route?: string };
  error.route = "/chat/share/tok-secret";
  const clean = new Error("plain");
  const event = new CustomEvent("open", { detail: { url: "/share/tok-secret" } });
  const crumb = { category: "console", data: { arguments: [error, clean, event] } };
  const args = scrubSentryBreadcrumb(crumb).data.arguments as Array<Record<string, unknown>>;
  assert.equal(args[0]!.name, "Error");
  assert.equal(args[0]!.message, "load /share/[token]");
  assert.equal(args[0]!.route, "/chat/share/[token]");
  assert.match(String(args[0]!.stack), /share\/\[token\]/);
  assert.equal(args[1], clean);
  assert.deepEqual(args[2], { type: "open", detail: { url: "/share/[token]" } });
  assert.equal(error.message, "load /share/tok-secret");
  assert.equal(error.route, "/chat/share/tok-secret");
  assert.doesNotMatch(JSON.stringify(args), /tok-secret/);
});

test("share token scrub visits a shared reference once and caps breadth", () => {
  let node: unknown = { path: "/share/tok-secret" };
  for (let level = 0; level < 8; level += 1) {
    const child = node;
    node = Array.from({ length: 10 }, () => child);
  }
  const started = performance.now();
  const scrubbed = scrubSentryEvent({ extra: { node } });
  assert.ok(performance.now() - started < 100);
  let leaf: unknown = (scrubbed.extra as { node: unknown }).node;
  for (let level = 0; level < 8; level += 1) leaf = (leaf as unknown[])[9];
  assert.deepEqual(leaf, { path: "/share/[token]" });

  const wide = Array.from({ length: 1500 }, () => "x");
  const capped = scrubSentryEvent({ extra: { wide } }).extra.wide as unknown[];
  assert.equal(capped.length, 1001);
  assert.equal(capped[1000], "[Truncated ~]");
});

test("share token scrub replaces unreadable values and does not throw", () => {
  const { proxy, revoke } = Proxy.revocable({}, {});
  revoke();
  const tricky = {
    get bad(): string {
      throw new Error("boom");
    },
    url: "/share/tok-secret",
  };
  const event = { extra: { proxy, tricky } };
  const scrubbed = scrubSentryEvent(event);
  const extra = scrubbed.extra as Record<string, Record<string, unknown> | string>;
  assert.equal(extra.proxy, "[Unreadable ~]");
  assert.deepEqual(extra.tricky, { bad: "[Unreadable ~]", url: "/share/[token]" });
  assert.doesNotThrow(() =>
    scrubSentryBreadcrumb({
      data: {
        arguments: [proxy],
        get odd() {
          throw new Error("x");
        },
      },
    }),
  );
});

test("replayAllowedForUrl decodes safely and checks share paths in any letter case", () => {
  assert.equal(replayAllowedForUrl("/search?q=100%"), true);
  assert.equal(replayAllowedForUrl("/search?q=100%25"), true);
  assert.equal(replayAllowedForUrl("/x?next=%E0%2Fshare%2Ftok-secret"), false);
  assert.equal(replayAllowedForUrl("/SHARE/tok-secret"), false);
  assert.equal(replayAllowedForUrl("/Chat/Share/tok-secret"), false);
});

test("share token scrub handles a bare shareToken and keeps non-URL span text", () => {
  assert.equal(
    scrubSentryBreadcrumb({ message: "shareToken=tok-secret&x=1" }).message,
    "shareToken=[token]&x=1",
  );
  assert.equal(
    scrubSentryBreadcrumb({ message: "/usr/share/zoneinfo/UTC" }).message,
    "/usr/share/zoneinfo/UTC",
  );
  const event = {
    spans: [
      { description: "Is it ready? see /share/tok-secret" },
      { description: "GET https://h/a?b=1" },
    ],
  };
  const spans = scrubSentryTransaction(event).spans;
  assert.equal(spans[0]!.description, "Is it ready? see /share/[token]");
  assert.equal(spans[1]!.description, "GET https://h/a");
});

test("share token scrub cuts only long text that can hold a share link", () => {
  const plain = "a".repeat(150_000);
  assert.equal(scrubSentryBreadcrumb({ message: plain }).message, plain);
  const withShare = `/share/tok-secret ${"a".repeat(150_000)}`;
  const scrubbed = scrubSentryBreadcrumb({ message: withShare }).message;
  assert.equal(scrubbed.length, 100_000 - "tok-secret".length + "[token]".length);
  assert.ok(scrubbed.startsWith("/share/[token] "));
});

test("share token scrub replaces tokens in property names", () => {
  const extra = { "/share/tok-a": 1, "/share/tok-b": 2, "/share/[token]": 3, ok: 4 };
  const scrubbed = scrubSentryEvent({ extra: { map: extra } }).extra.map;
  assert.deepEqual(scrubbed, {
    "/share/[token]": 1,
    "/share/[token]~2": 2,
    "/share/[token]~3": 3,
    ok: 4,
  });
  assert.deepEqual(Object.keys(extra), ["/share/tok-a", "/share/tok-b", "/share/[token]", "ok"]);
  const crumb = { data: { arguments: [{ "https://h/chat/share/tok-c": true }] } };
  const args = scrubSentryBreadcrumb(crumb).data.arguments as Array<Record<string, unknown>>;
  assert.deepEqual(args[0], { "https://h/chat/share/[token]": true });
});

test("scrubSentrySpan scrubs a standalone web vital span", () => {
  const span = {
    description: "button.save /share/tok-secret",
    data: {
      transaction: "/share/tok-secret",
      "url.full": "https://h/a?shareToken=tok-secret",
      nested: { path: "/chat/share/tok-secret" },
    },
  };
  const scrubbed = scrubSentrySpan(span);
  assert.equal(scrubbed.description, "button.save /share/[token]");
  assert.deepEqual(scrubbed.data, {
    transaction: "/share/[token]",
    "url.full": "https://h/a",
    nested: { path: "/chat/share/[token]" },
  });
  assert.equal(scrubSentrySpan({ description: "GET /api/x?y=1" }).description, "GET /api/x");
});
