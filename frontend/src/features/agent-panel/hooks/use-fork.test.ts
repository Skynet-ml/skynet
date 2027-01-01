import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const stubs: Record<string, string> = {
  "react-toastify":
    "export const toast = { info: (k) => globalThis.forkTestToasts.push(k), error: (k) => globalThis.forkTestToasts.push(k) };",
  "@/shared/lib/messages": "export const msg = (k) => k;",
  "@/features/local-engine/fork-place":
    "export const useForkPlace = () => ({ askForkPlace: async () => null, forkPlaceQuestion: null });",
  "../lib/conversation-api":
    "export const forkConversation = (id, turns) => new Promise((resolve) =>" +
    " globalThis.forkTestCalls.push({ id, turns, resolve }));" +
    "export const loadConversation = async () => ({ detail: null });",
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) {
      return {
        shortCircuit: true,
        url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}`,
      };
    }
    if (specifier === "../lib/fork") {
      return { shortCircuit: true, url: new URL("../lib/fork.ts", import.meta.url).href };
    }
    const base = specifier.startsWith("@/")
      ? new URL(`../../../${specifier.slice(2)}`, import.meta.url)
      : specifier.startsWith("./") && context.parentURL?.includes("/shared/")
        ? new URL(specifier, context.parentURL)
        : null;
    if (base && !/\.[a-z]+$/.test(base.pathname))
      return { shortCircuit: true, url: `${base.href}.ts` };
    return nextResolve(specifier, context);
  },
});

const { useFork } = await import("./use-fork.ts");
const { createRoot } = await import("react-dom/client");

interface Harness {
  forks: Array<{ id: string; turns: number; resolve: (v: unknown) => void }>;
  calls: string[];
  toasts: string[];
  fork: () => ReturnType<typeof useFork>;
  live: { current: { id: string | null; messages: unknown[]; busy: boolean } };
  unmount: () => Promise<void>;
}

const chat = [
  { role: "user" as const, content: "one" },
  { role: "assistant" as const, content: "re one" },
  { role: "user" as const, content: "two" },
  { role: "assistant" as const, content: "re two" },
];

// Mounts useFork on `messages` of the chat `id`; null is a chat that the server does not have.
async function mountFork(messages: unknown[] = chat, id: string | null = "src"): Promise<Harness> {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  const forks: Harness["forks"] = [];
  const toasts: string[] = [];
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
    forkTestCalls: forks,
    forkTestToasts: toasts,
  });
  const calls: string[] = [];
  const agent = {
    conversationId: id,
    messages,
    openConversation: (id: string, messages: unknown[]) =>
      void calls.push(`open:${id}:${messages.length}`),
  };
  const store = {
    setActiveId: (id: string | null) => void calls.push(`active:${id}`),
    upsertFromMeta: (id: string) => void calls.push(`list:${id}`),
    markSeen: (id: string) => void calls.push(`seen:${id}`),
  };
  const liveChatRef = {
    current: { id, messages, busy: false },
  };
  const state: { fork: ReturnType<typeof useFork> | null } = { fork: null };
  function Probe() {
    state.fork = useFork({ agent, store, liveChatRef, onLoaded: () => {} });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  await React.act(async () => root.render(React.createElement(Probe)));
  return {
    forks,
    calls,
    toasts,
    fork: () => state.fork!,
    live: liveChatRef,
    unmount: () => React.act(async () => root.unmount()),
  };
}

// Forks at `index` and answers the fork call with `result`.
async function forkAt(h: Harness, index: number, result: unknown) {
  await React.act(async () => {
    const done = h.fork().handleFork(index);
    h.forks[0]?.resolve(result);
    await done;
  });
}

test("a fork that ends after a chat switch keeps the panel on the other chat and lists the fork", async () => {
  const h = await mountFork();
  try {
    let done: Promise<void> | undefined;
    await React.act(async () => {
      done = h.fork().handleFork(3);
    });
    assert.equal(h.forks.length, 1);
    assert.equal(h.fork().forking, true);

    // The user opens another chat while the fork call runs.
    h.live.current = { id: "other", messages: [], busy: false };
    await React.act(async () => {
      h.forks[0]!.resolve({ id: "forked", title: "Fork" });
      await done;
    });
    assert.deepEqual(h.calls, ["list:forked"]);
    assert.equal(h.fork().forking, false);
  } finally {
    await h.unmount();
  }
});

test("a second fork during a pending one makes no second fork call", async () => {
  const h = await mountFork();
  try {
    await React.act(async () => {
      const first = h.fork().handleFork(3);
      await h.fork().handleFork(3);
      assert.equal(h.forks.length, 1);
      h.forks[0]!.resolve({ id: "forked", title: "Fork" });
      await first;
    });
    assert.equal(h.forks.length, 1);
    assert.equal(h.fork().forking, false);
  } finally {
    await h.unmount();
  }
});

test("a fork keeps the turns to its reply and opens the saved chat", async () => {
  for (const [index, turns] of [
    [1, 1],
    [3, 2],
  ] as const) {
    const h = await mountFork();
    try {
      await forkAt(h, index, { id: "forked", title: "one fork" });
      assert.deepEqual(
        h.forks.map((f) => [f.id, f.turns]),
        [["src", turns]],
      );
      assert.deepEqual(h.calls, [
        "list:forked",
        `open:forked:${index + 1}`,
        "active:forked",
        "seen:forked",
      ]);
      assert.equal(h.fork().forking, false);
    } finally {
      await h.unmount();
    }
  }
});

test("a user message and a chat that is not saved cannot fork", async () => {
  for (const [index, id] of [
    [2, "src"],
    [1, null],
  ] as const) {
    const h = await mountFork(chat, id);
    try {
      await React.act(() => h.fork().handleFork(index));
      assert.deepEqual([h.forks.length, h.calls, h.toasts], [0, [], []]);
    } finally {
      await h.unmount();
    }
  }
});

test("a fork of media with no saved copy says the fork is in the history and opens nothing", async () => {
  const withMedia = [
    { ...chat[0], media: [{ id: "m1", kind: "image", name: "a.png" }] },
    ...chat.slice(1),
  ];
  const h = await mountFork(withMedia);
  try {
    await forkAt(h, 3, { id: "forked", title: "Fork" });
    assert.deepEqual(h.toasts, ["agent.fork.in_history"]);
    assert.deepEqual(h.calls, ["list:forked"]);
    assert.equal(h.fork().forking, false);
  } finally {
    await h.unmount();
  }
});

test("a failed fork shows a toast and ends the fork", async () => {
  const h = await mountFork();
  try {
    await forkAt(h, 3, null);
    assert.deepEqual(h.toasts, ["agent.fork.response_failed"]);
    assert.deepEqual(h.calls, []);
    assert.equal(h.fork().forking, false);
  } finally {
    await h.unmount();
  }
});

// A message sent and answered before the fork call ends leaves the chat idle
// with new rows; a reply regenerated in place leaves it busy with the same rows.
for (const [name, extra, busy] of [
  [
    "a message sent and answered",
    [
      { role: "user", content: "three" },
      { role: "assistant", content: "four" },
    ],
    false,
  ],
  ["a reply regenerated", [], true],
] as const) {
  test(`${name} during the fork calls keeps the panel on the source chat`, async () => {
    const h = await mountFork();
    try {
      await React.act(async () => {
        const done = h.fork().handleFork(3);
        h.live.current = { id: "src", messages: [...chat, ...extra], busy };
        h.forks[0]!.resolve({ id: "forked", title: "Fork" });
        await done;
      });
      assert.deepEqual(h.calls, ["list:forked"]);
    } finally {
      await h.unmount();
    }
  });
}

test("a fork with a scheduled run whose copy did not load stays in the history", async () => {
  // Without the fork's own ids, the server refuses each send after a run.
  const h = await mountFork([
    { role: "user", content: "Check the build.", scheduled: { title: "Build" } },
    { role: "assistant", content: "Run report." },
  ]);
  try {
    await forkAt(h, 1, { id: "forked", title: "Fork" });
    assert.deepEqual(h.calls, ["list:forked"]);
    assert.equal(h.toasts.length, 1);
  } finally {
    await h.unmount();
  }
});
