/** The cards of Skynet's own tools: the stream, its reconnect, and the chats apart. */
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";

interface Stream {
  path: string;
  signal: AbortSignal;
  send: (event: string, data: unknown) => void;
  end: () => void;
}
const world = { streams: [] as Stream[], refuse: 0, open: (_path: string, _init: { signal: AbortSignal }) => new Response() };
world.open = (path, { signal }) => {
  if (world.refuse > 0) {
    world.refuse -= 1;
    return new Response("{}", { status: 404 });
  }
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({ start: (own) => void (controller = own) });
  const write = (text: string) => controller.enqueue(new TextEncoder().encode(text));
  write(": open\n\n");
  world.streams.push({
    path,
    signal,
    send: (event, data) => write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`),
    end: () => controller.close(),
  });
  return new Response(body);
};
Object.assign(globalThis, { world });
const stubs: Record<string, string> = {
  "@/shared/lib/api": "export const apiUrl = (path) => path; export const fetchWithAuthRetry = async (path, init) => world.open(path, init);",
  "@/shared/lib/messages": "export const msg = (key) => key; export const formatMsg = msg;",
  "@/shared/lib/paired-may": "export const pairedMay = () => true;",
  "@/shared/lib/runtime-env": "export const getRuntimeEnv = () => ({ apiUrl: '' }); export const isLocalMode = () => true;",
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}` };
    const target = specifier.startsWith("@/")
      ? new URL(`../../../${specifier.slice(2)}`, import.meta.url)
      : specifier.startsWith(".") && context.parentURL?.startsWith("file:")
        ? new URL(specifier, context.parentURL)
        : null;
    if (target && !/\.tsx?$/.test(target.pathname)) {
      const file = [".ts", "/index.ts"].map((end) => new URL(target.href + end)).find((url) => existsSync(url));
      if (file) return nextResolve(file.href, context);
    }
    return nextResolve(specifier, context);
  },
});
const { followToolCards, isToolCard } = await import("./engine-tool-cards.ts");

const tick = (ms = 5) => new Promise((resolve) => setTimeout(resolve, ms));
function reader() {
  const seen: Array<[string, unknown]> = [];
  const add = (name: string) => (value: { id?: string; requestId?: string } | string | ReadonlySet<string>) =>
    void seen.push([name, typeof value === "string" ? value : value instanceof Set ? [...value] : ((value as { id?: string }).id ?? (value as { requestId?: string }).requestId)]);
  return {
    seen,
    handlers: {
      onOpenCards: add("open"),
      onPendingApproval: add("approval"),
      onApprovalResolved: add("resolved"),
      onApprovalExpired: add("expired"),
      onUserInputRequest: add("input"),
      onUserInputResolved: add("answered"),
      onToolEnd: (ev: { tool: string; result: unknown }) => void seen.push([ev.tool, ev.result]),
    } as never,
  };
}
const approval = (id: string) => ({ id, tool: "submit_job", arguments: {} });
const form = (id: string) => ({ request_id: id, questions: [{ id: "q1", question: "Which one?" }] });

test("each chat gets its own cards, and a card is known until it closes", async () => {
  const one = reader();
  const two = reader();
  const stop = [followToolCards("c1", one.handlers), followToolCards("c 2", two.handlers)];
  await tick();
  const [a, b] = world.streams.splice(0) as [Stream, Stream];
  assert.deepEqual([a.path, b.path].map((path) => path.replace(/\?after=\d{16}$/, "")), ["/local/engine/chats/c1/tool-events", "/local/engine/chats/c%202/tool-events"]);
  a.send("pending_approval", approval("a1"));
  b.send("user_input_request", form("b1"));
  await tick();
  assert.deepEqual(one.seen, [["approval", "a1"]]);
  assert.deepEqual(two.seen, [["input", "b1"]]);
  assert.ok(isToolCard("a1") && isToolCard("b1"));
  a.send("approval_resolved", { ...approval("a1"), approved: true });
  b.send("user_input_resolved", { request_id: "b1" });
  await tick();
  assert.deepEqual([one.seen.at(-1), two.seen.at(-1)], [["resolved", "a1"], ["answered", "b1"]]);
  assert.ok(!isToolCard("a1") && !isToolCard("b1"));
  stop.forEach((each) => each());
  assert.ok(a.signal.aborted && b.signal.aborted);
});

test("the panel gets each ended call one time, with its object, and none from before the page loaded", async () => {
  const out = reader();
  const now = Date.now() * 1000 + 1_000_000;
  const end = (at: number, step: number) => ({ id: `call-${step}`, tool: "start_optimization", status: "ok", result: { step }, at });
  let stop = followToolCards("ends", out.handlers);
  await tick();
  const first = world.streams.splice(0)[0]!;
  first.send("tool_end", end(1, 0));
  first.send("tool_end", end(now, 1));
  await tick();
  // The user opens another chat and comes back.
  stop();
  stop = followToolCards("ends", out.handlers);
  await tick();
  const next = world.streams.splice(0)[0]!;
  assert.equal(next.path, `/local/engine/chats/ends/tool-events?after=${now}`);
  next.send("tool_end", end(now, 1));
  next.send("tool_end", end(now + 1, 2));
  await tick();
  assert.deepEqual(out.seen, [["start_optimization", { step: 1 }], ["start_optimization", { step: 2 }]]);
  stop();
});

test("a stream that ends opens again, and says which cards are still open", async () => {
  const out = reader();
  const stop = followToolCards("c3", out.handlers);
  await tick();
  const first = world.streams.splice(0)[0]!;
  first.send("pending_approval", approval("old"));
  first.send("pending_approval", approval("kept"));
  await tick();
  first.end();
  // Also a 404 gets a later try: the engine can still start.
  world.refuse = 1;
  await tick(1800);
  assert.equal(world.streams.length, 1);
  const next = world.streams.splice(0)[0]!;
  next.send("open_cards", { ids: ["kept"] });
  next.send("pending_approval", approval("kept"));
  await tick();
  assert.deepEqual(out.seen.slice(2), [["open", ["kept"]], ["approval", "kept"]]);
  assert.ok(isToolCard("kept") && !isToolCard("old"));
  stop();
  next.end();
  await tick(700);
  assert.equal(world.streams.length, 0);
});
