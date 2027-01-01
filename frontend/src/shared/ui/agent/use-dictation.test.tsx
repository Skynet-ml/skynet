/*
 * Mounts useDictation in jsdom with a fake mic, recorder and API. node --test
 * cannot load .tsx, so use-dictation.render.test.ts spawns this through jiti
 * inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, afterEach, it } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { asWritten, type Message } from "./model-parts";
import type { ModelTag } from "./types";
import type { StashedDraft } from "./draft-stash";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
// jsdom has no canvas; the wave already draws nothing when there is no context.
dom.window.HTMLCanvasElement.prototype.getContext = (() => null) as never;
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
});
after(() => dom.window.close());

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
}

class FakeTrack {
  stopped = false;
  stop() {
    this.stopped = true;
  }
}

class FakeStream {
  track = new FakeTrack();
  getTracks() {
    return [this.track];
  }
}

const recorders: FakeRecorder[] = [];

class FakeRecorder {
  /** The one type the browser records. jsdom says its vendor is Apple, so the hook tries MP4 first. */
  static only = "audio/webm;codecs=opus";
  /** The type the recorder says it records; empty, as some browsers say before start. */
  static reports = "";
  get mimeType() {
    return FakeRecorder.reports;
  }
  static isTypeSupported(type: string) {
    return type === FakeRecorder.only;
  }
  state: "inactive" | "recording" = "inactive";
  ondataavailable: ((ev: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  constructor() {
    recorders.push(this);
  }
  start() {
    this.state = "recording";
  }
  /** When set, stop() only queues the stop event, as a browser does; fireStop() sends it. */
  static lazyStop = false;
  stop() {
    this.state = "inactive";
    if (!FakeRecorder.lazyStop) this.onstop?.();
  }
  fireStop() {
    this.onstop?.();
  }
  /** Hand the hook one chunk of recorded audio. */
  speak(data = "voice") {
    this.ondataavailable?.({ data: new Blob([data]) });
  }
}

let micPrompts: Array<Deferred<FakeStream>> = [];
const asked: MediaStreamConstraints[] = [];
Object.defineProperty(dom.window.navigator, "mediaDevices", {
  configurable: true,
  value: {
    enumerateDevices: async () => [{ kind: "audioinput", label: "Desk mic", deviceId: "id-1" }],
    getUserMedia: (constraints: MediaStreamConstraints) => {
      asked.push(constraints);
      const prompt = deferred<FakeStream>();
      micPrompts.push(prompt);
      return prompt.promise;
    },
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
Object.assign(globalThis, { MediaRecorder: FakeRecorder });

// The hook's 500 ms tick and its clock run by hand, so a test never waits.
let now = 1_000_000;
Date.now = () => now;
let ticks: Array<() => void> = [];
dom.window.setInterval = ((fn: () => void) => {
  ticks.push(fn);
  return ticks.length;
}) as typeof dom.window.setInterval;
dom.window.clearInterval = ((id?: number) => {
  if (id) ticks[id - 1] = () => undefined;
}) as typeof dom.window.clearInterval;

interface Call {
  audio: Blob;
  signal?: AbortSignal | null;
  reply: Deferred<Response>;
}
let calls: Call[] = [];
globalThis.fetch = async (url, init) => {
  if (String(url).endsWith("/transcribe/live")) {
    return new Response(
      JSON.stringify({ url: "wss://speech.test/", model: "m", api_key: "k", max_seconds: 600 }),
      { headers: { "Content-Type": "application/json" } },
    );
  }
  const body = init?.body as FormData;
  const reply = deferred<Response>();
  calls.push({
    audio: body.get("audio") as Blob,
    signal: init?.signal,
    reply,
  });
  return reply.promise;
};

/** The provider's side of a live stream. */
class FakeSocket {
  static last: FakeSocket | null = null;
  bufferedAmount = 0;
  sent: unknown[] = [];
  closed = false;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: (() => void) | null = null;
  constructor(
    readonly url: string,
    readonly protocols: string[],
  ) {
    FakeSocket.last = this;
  }
  send(data: unknown) {
    this.sent.push(data);
  }
  close() {
    this.closed = true;
  }
  say(message: object) {
    return React.act(async () => this.onmessage?.({ data: JSON.stringify(message) }));
  }
  words(text: string, is_final = true) {
    return this.say({ tokens: [{ text, is_final }] });
  }
}

class FakeWorkletNode {
  static last: FakeWorkletNode | null = null;
  port = {
    onmessage: null as ((ev: { data: Float32Array | null }) => void) | null,
    postMessage: () => this.port.onmessage?.({ data: null }),
    close() {},
  };
  constructor() {
    FakeWorkletNode.last = this;
  }
  connect() {}
  disconnect() {}
  /** Hand the stream one block of mic samples. */
  speak() {
    this.port.onmessage?.({ data: new Float32Array(800) });
  }
}

class FakeAudioContext {
  sampleRate = 16_000;
  state = "running";
  destination = {};
  audioWorklet = { addModule: async () => {} };
  createMediaStreamSource() {
    return { connect() {} };
  }
  async resume() {}
  async close() {
    this.state = "closed";
  }
}

const settle = () => React.act(() => new Promise<void>((r) => setTimeout(r, 20)));

/** Start a take whose words stream live. */
async function startLive(view: { current: Dictation | null }) {
  Object.assign(globalThis, {
    WebSocket: FakeSocket,
    AudioWorkletNode: FakeWorkletNode,
    AudioContext: FakeAudioContext,
  });
  const stream = await startTake(view);
  await settle();
  const socket = FakeSocket.last!;
  assert.ok(socket, "the stream opened a socket");
  return { stream, socket };
}

const ok = (text: string) =>
  new Response(JSON.stringify({ text, provider: "test" }), {
    headers: { "Content-Type": "application/json" },
  });

const refusal = (status: number, code: string) =>
  new Response(JSON.stringify({ code, detail: code }), {
    status,
    headers: { "Content-Type": "application/json" },
  });

// The composer test below needs these browser parts too.
Object.assign(globalThis, {
  localStorage: dom.window.localStorage,
  // A file card needs this.
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
dom.window.matchMedia = (query: string) =>
  ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} }) as never;

const { PAIRED_ENV, pairedFetch } = await import("@/shared/lib/__fixtures__/paired-fetch");
const { createRoot } = await import("react-dom/client");
const { toast } = await import("react-toastify");
const { useDictation } = await import("./use-dictation");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { Composer } = await import("./composer");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { UserPrefsProvider } = await import("@/features/settings/hooks/use-user-prefs");
const { msg } = await import("@/shared/lib/messages");
const { DictationWave } = await import("./dictation-wave");
const { attachedFile, joinPastes } = await import("./pasted-text");
const { putDatasetChip } = await import("@/features/agent-panel/lib/dataset-chip");
type MessageKey = Parameters<typeof msg>[0];

type Dictation = ReturnType<typeof useDictation>;

async function mount(onRecording?: (file: File) => void) {
  const view: { current: Dictation | null; texts: string[]; notices: string[] } = {
    current: null,
    texts: [],
    notices: [],
  };
  function Harness() {
    view.current = useDictation({
      onText: (text) => view.texts.push(text),
      onNotice: (message) => view.notices.push(message),
      onRecording,
    });
    return null;
  }
  const container = document.createElement("div");
  const root = createRoot(container);
  await React.act(async () => root.render(<Harness />));
  return { view, unmount: () => React.act(async () => root.unmount()) };
}

async function startTake(view: { current: Dictation | null }) {
  await React.act(async () => {
    void view.current!.start();
  });
  const stream = new FakeStream();
  await React.act(async () => micPrompts.at(-1)!.resolve(stream));
  return stream;
}

/** Move the clock on and run one tick of the hook's timer. */
async function tickTo(ms: number) {
  now += ms;
  await React.act(async () => ticks.forEach((tick) => tick()));
}

afterEach(() => {
  FakeRecorder.lazyStop = false;
  FakeRecorder.only = "audio/webm;codecs=opus";
  FakeRecorder.reports = "";
  recorders.length = 0;
  micPrompts = [];
  ticks = [];
  calls = [];
  now += 60_000;
  FakeSocket.last = null;
  Object.assign(globalThis, {
    WebSocket: undefined,
    AudioWorkletNode: undefined,
    AudioContext: undefined,
  });
});

void it("starts one recorder when the mic button is clicked twice during the prompt", async () => {
  const { view, unmount } = await mount();
  await React.act(async () => {
    void view.current!.start();
    void view.current!.start();
  });
  assert.equal(view.current!.starting, true);
  assert.equal(micPrompts.length, 1);
  await React.act(async () => micPrompts[0]!.resolve(new FakeStream()));
  assert.equal(recorders.length, 1);
  assert.equal(view.current!.starting, false);
  assert.equal(view.current!.state.kind, "rec");
  await unmount();
});

void it("closes the mic when the host unmounts during the prompt", async () => {
  const { view, unmount } = await mount();
  await React.act(async () => {
    void view.current!.start();
  });
  await unmount();
  const stream = new FakeStream();
  await React.act(async () => micPrompts[0]!.resolve(stream));
  assert.equal(recorders.length, 0);
  assert.equal(stream.track.stopped, true);
});

void it("records with no request, then sends the whole take once and hands back its text", async () => {
  const { view, unmount } = await mount();
  const stream = await startTake(view);
  recorders[0]!.speak("one ");
  await tickTo(5000);
  recorders[0]!.speak("two");
  await tickTo(5000);
  const whileRecording = calls.length;
  await React.act(async () => view.current!.finish());
  const kind = view.current!.state.kind;
  const sent = calls.length;
  const audio = await calls[0]!.audio.text();
  await React.act(async () => calls[0]!.reply.resolve(ok("  hello there ")));
  const after = view.current!.state.kind;
  const texts = [...view.texts];
  await unmount();
  assert.equal(whileRecording, 0);
  assert.equal(kind, "busy");
  assert.equal(sent, 1);
  assert.equal(audio, "one two");
  assert.equal(stream.track.stopped, true);
  assert.equal(after, "idle");
  assert.deepEqual(texts, ["hello there"]);
});

void it("a long take waits with an estimate from the length of the takes before it", async (t) => {
  const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
  dom.window.localStorage.clear();
  resetLayoutHintsForTests();
  t.mock.method(performance, "now", () => now);
  t.mock.method(globalThis, "setInterval", dom.window.setInterval);
  t.mock.method(globalThis, "clearInterval", dom.window.clearInterval);
  const { view, unmount } = await mount();
  const transcribe = async (seconds: number, waitMs: number) => {
    await startTake(view);
    recorders.at(-1)!.speak();
    await tickTo(seconds * 1000);
    await React.act(async () => view.current!.finish());
    await tickTo(waitMs);
    const shown = view.current!.wait;
    await React.act(async () => calls.at(-1)!.reply.resolve(ok("words")));
    return shown;
  };
  const first = await transcribe(10, 6000);
  const second = await transcribe(30, 2000);
  const after = view.current!.wait;
  await unmount();
  assert.equal(first?.secondsLeft, null, "nothing says how long the first one takes");
  // 10 seconds of speech took 6, so 30 seconds take 18, and the line shows before 5 seconds.
  assert.equal(Math.round(second?.secondsLeft ?? 0), 16);
  assert.equal(after, null);
});

void it("a live take whose stream fails waits for its clip, and teaches no live time", async (t) => {
  const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
  t.mock.method(performance, "now", () => now);
  t.mock.method(globalThis, "setInterval", dom.window.setInterval);
  t.mock.method(globalThis, "clearInterval", dom.window.clearInterval);
  dom.window.localStorage.clear();
  resetLayoutHintsForTests();
  const { view, unmount } = await mount();
  /** Fail a live stream 6 seconds after its take ends, then answer its clip 6 seconds later. */
  const failLive = async () => {
    const { socket } = await startLive(view);
    await React.act(async () => socket.onopen!());
    recorders.at(-1)!.speak();
    await tickTo(10_000);
    await React.act(async () => view.current!.finish());
    await tickTo(6000);
    const live = view.current!.wait;
    await React.act(async () => socket.onclose!());
    await settle();
    await tickTo(6000);
    const clip = view.current!.wait;
    await React.act(async () => calls.at(-1)!.reply.resolve(ok("words")));
    return { live, clip };
  };
  const first = await failLive();
  const second = await failLive();
  await unmount();
  assert.equal(first.live?.elapsedMs, 6000);
  assert.equal(first.clip?.elapsedMs, 6000, "the clip is a wait of its own");
  assert.equal(second.live?.secondsLeft, null, "the failed stream taught nothing");
  assert.ok(second.clip?.fraction, "the clip before it gives an estimate");
});

void it("an unmount during a take sends nothing and releases the mic", async () => {
  const { view, unmount } = await mount();
  const stream = await startTake(view);
  recorders[0]!.speak();
  await unmount();
  assert.equal(calls.length, 0);
  assert.equal(stream.track.stopped, true);
});

void it("sends the take when the browser stops the recorder by itself", async () => {
  const { view, unmount } = await mount();
  const stream = await startTake(view);
  recorders[0]!.speak();
  // The mic goes away: the browser stops the recorder with no call to finish().
  await React.act(async () => {
    recorders[0]!.state = "inactive";
    recorders[0]!.fireStop();
  });
  const kind = view.current!.state.kind;
  const sent = calls.length;
  await tickTo(10_000);
  const afterTick = calls.length;
  await React.act(async () => calls[0]!.reply.resolve(ok("kept words")));
  const texts = [...view.texts];
  await unmount();
  assert.equal(kind, "busy");
  assert.equal(sent, 1);
  assert.equal(afterTick, 1);
  assert.equal(stream.track.stopped, true);
  assert.deepEqual(texts, ["kept words"]);
});

void it("names the file by the type the recorder reports", async () => {
  // No asked-for type is supported, so the browser picks one itself.
  FakeRecorder.only = "";
  FakeRecorder.reports = "audio/mp4";
  const { view, unmount } = await mount();
  await startTake(view);
  recorders[0]!.speak("x");
  await React.act(async () => view.current!.finish());
  const call = calls.at(-1)!;
  await unmount();
  assert.equal((call.audio as File).name, "take.m4a");
  assert.equal(call.audio.type, "audio/mp4");
});

void it("unmount aborts the final request", async () => {
  const { view, unmount } = await mount();
  await startTake(view);
  recorders[0]!.speak();
  await React.act(async () => view.current!.finish());
  const final = calls.at(-1)!;
  await unmount();
  assert.equal(final.signal?.aborted, true);
});

void it("releases the mic when the recorder cannot start", async () => {
  const { view, unmount } = await mount();
  const start = FakeRecorder.prototype.start;
  FakeRecorder.prototype.start = () => {
    throw new Error("NotSupportedError");
  };
  let stream: FakeStream;
  try {
    stream = await startTake(view);
  } finally {
    FakeRecorder.prototype.start = start;
  }
  const state = view.current!.state;
  await unmount();
  assert.equal(stream.track.stopped, true);
  assert.deepEqual(state, { kind: "err", message: msg("agent.composer.mic_unavailable") });
});

for (const [name, reply] of [
  ["fails", () => refusal(502, "transcription.failed")],
  ["returns no words", () => ok("  ")],
] as const) {
  void it(`shows an error and inserts nothing when the final call ${name}`, async () => {
    const { view, unmount } = await mount();
    await startTake(view);
    recorders[0]!.speak();
    await React.act(async () => view.current!.finish());
    await React.act(async () => calls.at(-1)!.reply.resolve(reply()));
    const state = view.current!.state;
    await unmount();
    assert.deepEqual(state, { kind: "err", message: msg("agent.composer.transcribe_failed") });
    assert.deepEqual(view.texts, []);
  });
}

void it("drops the final text when the host unmounts while the final call runs", async () => {
  const { view, unmount } = await mount();
  await startTake(view);
  recorders[0]!.speak();
  await React.act(async () => view.current!.finish());
  const final = calls.at(-1)!;
  await unmount();
  await React.act(async () => final.reply.resolve(ok("late words")));
  assert.deepEqual(view.texts, []);
});

void it("sends no final call when the host unmounts before the stop event", async () => {
  FakeRecorder.lazyStop = true;
  const { view, unmount } = await mount();
  await startTake(view);
  recorders[0]!.speak();
  await React.act(async () => view.current!.finish());
  await unmount();
  await React.act(async () => recorders[0]!.fireStop());
  assert.equal(calls.length, 0);
  assert.deepEqual(view.texts, []);
});

/** A recorder the browser refuses to build, with or without a mime type. */
class BrokenRecorder {
  static isTypeSupported() {
    return true;
  }
  constructor() {
    throw new Error("NotSupportedError");
  }
}

/** Hold the window's timeouts by hand, so a test fires the error dismiss itself. */
function fakeTimeouts() {
  const pending = new Map<number, () => void>();
  let next = 1;
  const { setTimeout: set, clearTimeout: clear } = dom.window;
  dom.window.setTimeout = ((fn: () => void) => {
    pending.set(next, fn);
    return next++;
  }) as typeof dom.window.setTimeout;
  dom.window.clearTimeout = ((id?: number) => {
    if (id) pending.delete(id);
  }) as typeof dom.window.clearTimeout;
  return {
    pending,
    restore() {
      dom.window.setTimeout = set;
      dom.window.clearTimeout = clear;
    },
  };
}

void it("shows an error and releases the mic when the recorder cannot be built", async () => {
  Object.assign(globalThis, { MediaRecorder: BrokenRecorder });
  try {
    const { view, unmount } = await mount();
    const stream = await startTake(view);
    const state = view.current!.state;
    const built = recorders.length;
    await unmount();
    assert.deepEqual(state, { kind: "err", message: msg("agent.composer.mic_unavailable") });
    assert.equal(built, 0);
    assert.equal(stream.track.stopped, true);
  } finally {
    Object.assign(globalThis, { MediaRecorder: FakeRecorder });
  }
});

void it("a second failure restarts the error's dismiss timer", async () => {
  const timers = fakeTimeouts();
  Object.assign(globalThis, { MediaRecorder: BrokenRecorder });
  try {
    const { view, unmount } = await mount();
    await startTake(view);
    const [first] = timers.pending.keys();
    await startTake(view);
    const waiting = [...timers.pending.keys()];
    await React.act(async () => timers.pending.get(waiting[0]!)!());
    const kind = view.current!.state.kind;
    await unmount();
    assert.equal(waiting.length, 1);
    assert.notEqual(waiting[0], first);
    assert.equal(kind, "idle");
  } finally {
    timers.restore();
    Object.assign(globalThis, { MediaRecorder: FakeRecorder });
  }
});

void it("unmount clears the error's dismiss timer", async () => {
  const timers = fakeTimeouts();
  Object.assign(globalThis, { MediaRecorder: BrokenRecorder });
  try {
    const { view, unmount } = await mount();
    await startTake(view);
    const before = timers.pending.size;
    await unmount();
    assert.equal(before, 1);
    assert.equal(timers.pending.size, 0);
  } finally {
    timers.restore();
    Object.assign(globalThis, { MediaRecorder: FakeRecorder });
  }
});

/** Mount a composer in the page, so focus moves as it does in a browser. */
async function mountComposer() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <UserPrefsProvider>
          <Composer value="" onChange={() => {}} onSubmit={() => {}} />
        </UserPrefsProvider>
      </LocaleProvider>,
    ),
  );
  const button = (key: MessageKey) =>
    container.querySelector<HTMLButtonElement>(`button[aria-label="${msg(key)}"]`);
  const record = async () => {
    await React.act(async () => button("agent.composer.record")!.click());
    await React.act(async () => micPrompts.at(-1)!.resolve(new FakeStream()));
  };
  const frame = () => React.act(() => new Promise<void>((r) => setTimeout(r, 50)));
  return {
    container,
    button,
    record,
    frame,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

void it("focus returns to the editor when a failed take's error closes", async () => {
  const timers = fakeTimeouts();
  try {
    const composer = await mountComposer();
    await composer.record();
    recorders[0]!.speak();
    const finish = composer.button("agent.composer.record_finish")!;
    finish.focus();
    await React.act(async () => finish.click());
    // Finish gives way to the disabled Send. A browser then moves focus to the
    // body; jsdom keeps it on the button, so the test does that step.
    const disabled = composer.button("agent.composer.record")!.disabled;
    const elsewhere = document.createElement("input");
    document.body.append(elsewhere);
    elsewhere.focus();
    elsewhere.remove();
    const dropped = document.activeElement === document.body;
    await React.act(async () => calls.at(-1)!.reply.resolve(refusal(502, "transcription.failed")));
    await React.act(async () => [...timers.pending.values()].forEach((fire) => fire()));
    await composer.frame();
    const editor = composer.container.querySelector(".ProseMirror");
    const focused = document.activeElement === editor;
    await composer.unmount();
    assert.equal(disabled, true);
    assert.equal(dropped, true);
    assert.ok(editor);
    assert.equal(focused, true);
  } finally {
    timers.restore();
  }
});

void it("puts Stop in the Send slot while a take records", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  let stops = 0;
  const render = (streaming: boolean) =>
    root.render(
      <LocaleProvider initialLocale="en">
        <UserPrefsProvider>
          <Composer
            value=""
            onChange={() => {}}
            onSubmit={() => {}}
            onStop={() => (stops += 1)}
            streaming={streaming}
            sendAriaLabel="send"
            stopAriaLabel="stop"
            barEnd={<span data-bar="" />}
          />
        </UserPrefsProvider>
      </LocaleProvider>,
    );
  const named = (label: string) =>
    container.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`);
  await React.act(async () => render(false));
  // Send sits in a wrapper that slides it in; Stop takes that wrapper's place in the row.
  const slot = named("send")!.parentElement!.parentElement;
  // The settings bar sits outside the box that holds Send.
  assert.equal(container.querySelector("[data-bar]")!.closest(".rounded-soft"), null);
  await React.act(async () => named(msg("agent.composer.record"))!.click());
  await React.act(async () => micPrompts.at(-1)!.resolve(new FakeStream()));
  recorders[0]!.speak();
  const finish = named(msg("agent.composer.record_finish"))!;
  // Stop has its own wrapper too, so it can fade out in place.
  const stopBox = finish.parentElement!;
  const during = {
    // As in the Claude app, Send stays at the inline end of Stop, so the user can send at once.
    sendAfterStop: stopBox.nextElementSibling === named("send")?.parentElement,
    sendEnabled: named("send")?.disabled === false,
    mic: named(msg("agent.composer.record")),
    sameSlot: stopBox.parentElement === slot,
    focused: document.activeElement === finish,
  };
  // A reply that streams now keeps one Stop, and it ends the take.
  await React.act(async () => render(true));
  const replyStop = named("stop");
  await React.act(async () => named(msg("agent.composer.record_finish"))!.click());
  const busyStop = named("stop");
  const sent = calls.length;
  await React.act(async () => root.unmount());
  container.remove();
  assert.deepEqual(during, {
    sendAfterStop: true,
    sendEnabled: true,
    mic: null,
    sameSlot: true,
    focused: true,
  });
  assert.equal(replyStop, null);
  assert.equal(busyStop, null, "a second click cannot stop the reply");
  assert.equal(sent, 1);
  assert.equal(stops, 0);
});

type HostProps = Partial<
  Pick<
    React.ComponentProps<typeof Composer>,
    "chatKey" | "onUpdate" | "disabled" | "sendBlocked" | "streaming" | "onRecording"
  >
>;
type MidTurnQueue = NonNullable<React.ComponentProps<typeof Composer>["midTurn"]>;

/** Mount a composer that keeps its draft, as a chat does, and count its sends. */
async function mountDraftComposer(
  initial: string,
  midTurn?: MidTurnQueue,
  first: HostProps = {},
  tags: readonly ModelTag[] = [],
) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const sent: string[] = [];
  const sentTags: Array<readonly ModelTag[]> = [];
  const state = { value: initial, set: (_props: HostProps) => {} };
  function Host() {
    const [value, setValue] = React.useState(initial);
    const [modelTags, setModelTags] = React.useState(tags);
    const [props, setProps] = React.useState<HostProps>({ chatKey: 1, ...first });
    state.value = value;
    state.set = (next) => setProps((current) => ({ ...current, ...next }));
    return (
      <Composer
        value={value}
        modelTags={modelTags}
        onChange={(text, next) => {
          setValue(text);
          setModelTags(next ?? []);
        }}
        onSubmit={() => {
          sent.push(value);
          sentTags.push(modelTags);
          setValue("");
        }}
        sendAriaLabel="send"
        midTurn={midTurn}
        {...props}
      />
    );
  }
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <UserPrefsProvider>
          <Host />
        </UserPrefsProvider>
      </LocaleProvider>,
    ),
  );
  const named = (label: string) =>
    container.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`);
  await React.act(async () => named(msg("agent.composer.record"))!.click());
  await React.act(async () => micPrompts.at(-1)!.resolve(new FakeStream()));
  recorders[0]!.speak();
  return {
    named,
    sent,
    sentTags,
    state,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

void it("Send during a take ends it, waits for the words, then sends the draft with them once", async () => {
  const composer = await mountDraftComposer("hello");
  const send = composer.named("send")!;
  await React.act(async () => send.click());
  const stopped = recorders[0]!.state;
  const waited = [...composer.sent];
  // A second click while the words come back must not send twice.
  await React.act(async () => composer.named("send")?.click());
  await React.act(async () => calls.at(-1)!.reply.resolve(ok("there")));
  await settle();
  const sent = [...composer.sent];
  const requests = calls.length;
  await composer.unmount();
  assert.equal(stopped, "inactive");
  assert.deepEqual(waited, []);
  assert.equal(requests, 1);
  assert.deepEqual(sent, ["hello there"]);
});

void it("Send during a raw take waits for the file, then sends once", async () => {
  const files: File[] = [];
  const stored = deferred<boolean>();
  const composer = await mountDraftComposer("hello", undefined, {
    onRecording: (file) => {
      files.push(file);
      return stored.promise;
    },
  });
  await React.act(async () => composer.named("send")!.click());
  await settle();
  const waited = [...composer.sent];
  await React.act(async () => stored.resolve(true));
  await settle();
  const sent = [...composer.sent];
  await composer.unmount();
  assert.equal(files.length, 1);
  assert.deepEqual(waited, []);
  assert.deepEqual(sent, ["hello"]);
  assert.equal(calls.length, 0);
});

void it("Send during a raw take sends nothing when the file is refused or its upload fails", async () => {
  const composer = await mountDraftComposer("hello", undefined, {
    onRecording: () => Promise.resolve(false),
  });
  await React.act(async () => composer.named("send")!.click());
  await settle();
  const sent = [...composer.sent];
  await composer.unmount();
  assert.deepEqual(sent, []);
});

void it("a raw take that ends after a chat change goes to the chat where it started", async () => {
  const got: string[] = [];
  const into = (chat: string) => () => (got.push(chat), Promise.resolve(true));
  const composer = await mountDraftComposer("hello", undefined, { onRecording: into("first") });
  await React.act(async () => composer.state.set({ chatKey: 2, onRecording: into("second") }));
  await settle();
  await composer.unmount();
  assert.deepEqual(got, ["first"]);
  assert.deepEqual(composer.sent, []);
});

const notes = attachedFile("notes.md", "Some notes");
const dataset = attachedFile("rows.csv", "a,b");
const withNotes = (text: string) => joinPastes({ text, pastes: [], files: [notes] });
const haiku = (at: [number, number]): ModelTag => ({
  value: "anthropic/claude-haiku-5-5",
  label: "Haiku 5.5",
  at: [at],
});

for (const [name, draft, sent, tags, sentTags] of [
  ["a file card", withNotes("hello"), withNotes("hello there"), [], []],
  ["a file card with no typed text", withNotes(""), withNotes("there"), [], []],
  ["a file card, after a space", withNotes("hello "), withNotes("hello there"), [], []],
  [
    "a dataset card",
    putDatasetChip("hello", dataset, null),
    putDatasetChip("hello there", dataset, null),
    [],
    [],
  ],
  [
    "a file card, after a model tag",
    withNotes("Ask @Haiku 5.5"),
    withNotes("Ask @Haiku 5.5 there"),
    [haiku([4, 14])],
    [haiku([4, 14])],
  ],
  [
    "a file card, after a model tag that moves",
    withNotes("  Ask @Haiku 5.5"),
    withNotes("Ask @Haiku 5.5 there"),
    [haiku([6, 16])],
    [haiku([4, 14])],
  ],
] as Array<[string, string, string, ModelTag[], ModelTag[]]>) {
  void it(`the words of a take join the typed text before ${name}`, async () => {
    const composer = await mountDraftComposer(draft, undefined, {}, tags);
    await React.act(async () => composer.named("send")!.click());
    await React.act(async () => calls.at(-1)!.reply.resolve(ok("there")));
    await settle();
    const messages = [...composer.sent];
    const messageTags = [...composer.sentTags];
    await composer.unmount();
    assert.deepEqual(messages, [sent]);
    assert.deepEqual(messageTags, [sentTags]);
  });
}

void it("Send during a take that fails sends nothing and keeps the draft", async () => {
  const composer = await mountDraftComposer("hello");
  await React.act(async () => composer.named("send")!.click());
  await React.act(async () => calls.at(-1)!.reply.resolve(refusal(502, "transcription.failed")));
  await settle();
  const sent = [...composer.sent];
  const draft = composer.state.value;
  await composer.unmount();
  assert.deepEqual(sent, []);
  assert.equal(draft, "hello");
});

void it("a transcript that comes back empty sends nothing and keeps the draft", async () => {
  const composer = await mountDraftComposer("hello");
  await React.act(async () => composer.named("send")!.click());
  await React.act(async () => calls.at(-1)!.reply.resolve(ok("  ")));
  await settle();
  const sent = [...composer.sent];
  const draft = composer.state.value;
  await composer.unmount();
  assert.deepEqual(sent, []);
  assert.equal(draft, "hello");
});

void it("a chat change after Send keeps the words in the draft and sends nothing", async () => {
  const composer = await mountDraftComposer("hello");
  await React.act(async () => composer.named("send")!.click());
  await React.act(async () => composer.state.set({ chatKey: 2 }));
  await React.act(async () => calls.at(-1)!.reply.resolve(ok("there")));
  await settle();
  const sent = [...composer.sent];
  const draft = composer.state.value;
  await composer.unmount();
  assert.deepEqual(sent, []);
  assert.equal(draft, "hello there");
});

void it("a chat change ends a running take, and its words go to the chat it started in", async () => {
  const words: Record<string, string> = { a: "hello", b: "" };
  const onUpdate = (chat: string) => (update: (text: string) => Message) => {
    words[chat] = asWritten(update(words[chat]!)).text;
  };
  const composer = await mountDraftComposer("hello", undefined, { onUpdate: onUpdate("a") });
  await React.act(async () => composer.state.set({ chatKey: 2, onUpdate: onUpdate("b") }));
  const stopped = recorders[0]!.state;
  await React.act(async () => calls.at(-1)?.reply.resolve(ok("there")));
  await settle();
  await composer.unmount();
  assert.equal(stopped, "inactive", "the microphone does not stay on in the other chat");
  assert.deepEqual(words, { a: "hello there", b: "" });
});

for (const [name, props] of [
  ["is disabled", { disabled: true }],
  ["must wait", { sendBlocked: "A file uploads" }],
] as const) {
  void it(`a composer that ${name} when the words arrive keeps them and sends nothing`, async () => {
    const composer = await mountDraftComposer("hello");
    await React.act(async () => composer.named("send")!.click());
    await React.act(async () => composer.state.set(props));
    await React.act(async () => calls.at(-1)!.reply.resolve(ok("there")));
    await settle();
    await React.act(async () => composer.state.set({ disabled: false, sendBlocked: null }));
    await settle();
    const sent = [...composer.sent];
    const draft = composer.state.value;
    await composer.unmount();
    assert.deepEqual(sent, [], "a later change does not send by itself");
    assert.equal(draft, "hello there");
  });
}

void it("Send during a take queues the message while a reply streams", async () => {
  const queued: string[] = [];
  const composer = await mountDraftComposer("hello", {
    steering: [],
    queued: [],
    queue: (text: string) => queued.push(text),
  } as unknown as MidTurnQueue);
  await React.act(async () => composer.state.set({ streaming: true }));
  await React.act(async () => composer.named(msg("agent.composer.queue"))!.click());
  await React.act(async () => calls.at(-1)!.reply.resolve(ok("there")));
  await settle();
  const sent = [...composer.sent];
  const draft = composer.state.value;
  await composer.unmount();
  assert.deepEqual(queued, ["hello there"]);
  assert.deepEqual(sent, []);
  assert.equal(draft, "");
});

void it("a live stream lost after Send keeps the cut-off words and sends nothing", async () => {
  Object.assign(globalThis, {
    WebSocket: FakeSocket,
    AudioWorkletNode: FakeWorkletNode,
    AudioContext: FakeAudioContext,
  });
  const composer = await mountDraftComposer("hello");
  await settle();
  const socket = FakeSocket.last!;
  await React.act(async () => socket.onopen!());
  await socket.words("the");
  await React.act(async () => composer.named("send")!.click());
  await React.act(async () => socket.onclose!());
  await settle();
  const sent = [...composer.sent];
  const draft = composer.state.value;
  await composer.unmount();
  assert.deepEqual(sent, []);
  assert.equal(draft, "hello the");
});

void it("shows the recording strip in the composer", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <UserPrefsProvider>
          <Composer value="" onChange={() => {}} onSubmit={() => {}} />
        </UserPrefsProvider>
      </LocaleProvider>,
    ),
  );
  const mic = container.querySelector(`button[aria-label="${msg("agent.composer.record")}"]`);
  assert.ok(mic, container.innerHTML);
  await React.act(async () => (mic as HTMLButtonElement).click());
  // A second click during the mic prompt must not start a second take.
  assert.equal((mic as HTMLButtonElement).disabled, true);
  await React.act(async () => micPrompts.at(-1)!.resolve(new FakeStream()));
  recorders[0]!.speak();
  await tickTo(3000);

  assert.equal(container.querySelector(".ProseMirror"), null);
  const strip = container.querySelector("canvas")?.parentElement;
  assert.ok(strip, container.innerHTML);
  // Stop dictation is the only control of a take: the strip has no button.
  assert.equal(strip.querySelector("button"), null);
  // Screen readers hear the state from an always-mounted status outside the strip.
  assert.equal(strip.closest('[role="status"]'), null);
  const announced = () =>
    [...container.querySelectorAll('p[role="status"]')].map((p) => p.textContent).join("|");
  assert.match(announced(), new RegExp(msg("agent.composer.recording")));
  // No preview request goes out while the user records.
  assert.equal(calls.length, 0);
  // The strip shows only the waveform: no recording dot and no timer.
  assert.equal(strip.querySelector('span[dir="ltr"]'), null);
  assert.equal(strip.querySelector(".animate-ping, .motion-safe\\:animate-ping"), null);

  const finish = container.querySelector(
    `button[aria-label="${msg("agent.composer.record_finish")}"]`,
  );
  assert.ok(finish, container.innerHTML);
  await React.act(async () => (finish as HTMLButtonElement).click());
  assert.equal(calls.length, 1);
  assert.ok(container.textContent?.includes(msg("agent.composer.transcribing")));
  assert.match(announced(), new RegExp(msg("agent.composer.transcribing")));
  assert.equal(strip.querySelector("button"), null);
  assert.match(strip.querySelector("canvas")!.className, /(^|\s)text-muted-foreground(\s|$)/);
  await React.act(async () => root.unmount());
  container.remove();
});

/** A 2D context that records the line the wave draws. */
function fakePen() {
  const pen = {
    strokeStyle: "",
    globalAlpha: 1,
    lineWidth: 0,
    lineJoin: "",
    strokes: [] as Array<{ alpha: number; width: number; ys: number[] }>,
    ys: [] as number[],
    clearRect() {},
    setTransform() {},
    beginPath() {
      pen.ys = [];
    },
    moveTo(_x: number, y: number) {
      pen.ys.push(y);
    },
    lineTo(_x: number, y: number) {
      pen.ys.push(y);
    },
    stroke() {
      pen.strokes.push({ alpha: pen.globalAlpha, width: pen.lineWidth, ys: pen.ys });
    },
  };
  return pen;
}

/** Render the wave with a fake pen, a 100 by 24 canvas and a loud mic. */
async function drawWave(props: { stream: unknown; processing?: boolean }, frames = 1) {
  class FakeAudio {
    state = "running";
    resume = async () => undefined;
    close = async () => undefined;
    createAnalyser = () => ({
      fftSize: 0,
      // A loud frame: every sample far from the 128 midpoint.
      getByteTimeDomainData: (frame: Uint8Array) => frame.fill(255),
    });
    createMediaStreamSource = () => ({ connect: () => undefined });
  }
  const proto = dom.window.HTMLCanvasElement.prototype;
  const { getContext, getBoundingClientRect } = proto;
  const pen = fakePen();
  proto.getContext = (() => pen) as never;
  proto.getBoundingClientRect = (() => ({ width: 100, height: 24 })) as never;
  const queued: FrameRequestCallback[] = [];
  const raf = globalThis.requestAnimationFrame;
  globalThis.requestAnimationFrame = (fn) => queued.push(fn);
  Object.assign(dom.window, { AudioContext: FakeAudio });
  const container = document.createElement("div");
  const root = createRoot(container);
  try {
    await React.act(async () =>
      root.render(<DictationWave stream={props.stream as never} processing={props.processing} />),
    );
    for (let i = 1; i < frames; i++) queued.shift()?.(0);
    await React.act(async () => root.unmount());
  } finally {
    proto.getContext = getContext;
    proto.getBoundingClientRect = getBoundingClientRect;
    globalThis.requestAnimationFrame = raf;
    Object.assign(dom.window, { AudioContext: undefined });
  }
  return pen.strokes;
}

void it("the wave draws one thin line that moves with the mic level, flat at both ends", async () => {
  const strokes = await drawWave({ stream: new FakeStream() }, 6);
  const last = strokes.at(-1)!;
  assert.equal(strokes.length, 6);
  assert.equal(last.width, 1.5);
  assert.equal(last.alpha, 0.7);
  // One point every 2 px across 100 px.
  assert.equal(last.ys.length, 51);
  assert.equal(last.ys[0], 12);
  assert.ok(Math.abs(last.ys.at(-1)! - 12) < 1e-9);
  assert.ok(
    last.ys.some((y) => Math.abs(y - 12) > 1),
    `${last.ys}`,
  );
});

void it("while processing, the wave draws a flat, dim line", async () => {
  const strokes = await drawWave({ stream: null, processing: true });
  assert.equal(strokes.length, 1);
  assert.ok(Math.abs(strokes[0]!.alpha - 0.35 * 0.7) < 1e-9);
  assert.ok(strokes[0]!.ys.every((y) => y === 12));
});

void it("streams the words while the user talks and hands them over at Stop", async () => {
  const { view, unmount } = await mount();
  const { stream, socket } = await startLive(view);
  recorders[0]!.speak();
  // Audio from before the socket opens is kept and follows the settings.
  FakeWorkletNode.last!.speak();
  assert.equal(socket.sent.length, 0);
  await React.act(async () => socket.onopen!());
  assert.deepEqual(socket.protocols, ["soniox-api-key", "k"]);
  const settings = JSON.parse(socket.sent[0] as string) as Record<string, unknown>;
  assert.equal(settings.model, "m");
  assert.equal(settings.sample_rate, 16_000);
  assert.equal((socket.sent[1] as ArrayBuffer).byteLength, 1600);

  await socket.words("Fix ");
  await socket.words("the tex", false);
  assert.deepEqual(view.current!.live, { final: "Fix ", partial: "the tex" });
  await React.act(async () => view.current!.finish());
  assert.equal(view.current!.state.kind, "busy");
  assert.equal(socket.sent.at(-1), "", "an empty text frame ends the audio");
  FakeWorkletNode.last!.speak();
  assert.equal(socket.sent.at(-1), "", "no audio follows the end");
  await socket.say({ tokens: [{ text: "the test.", is_final: true }], finished: true });
  assert.deepEqual(view.texts, ["Fix the test."]);
  assert.deepEqual(view.notices, []);
  assert.equal(calls.length, 0, "the recording is not sent too");
  assert.equal(view.current!.state.kind, "idle");
  assert.deepEqual(view.current!.live, { final: "", partial: "" });
  assert.ok(stream.track.stopped);
  assert.ok(socket.closed);
  await unmount();
});

void it("stops after 60 seconds with no new words and keeps the text", async () => {
  const { view, unmount } = await mount();
  const { socket } = await startLive(view);
  await React.act(async () => socket.onopen!());
  await tickTo(50_000);
  await socket.words("One");
  await tickTo(59_000);
  assert.equal(view.current!.state.kind, "rec", "new words restart the count");
  await tickTo(1_000);
  assert.equal(view.current!.state.kind, "busy");
  await socket.say({ finished: true });
  assert.deepEqual(view.texts, ["One"]);
  assert.deepEqual(view.notices, [msg("agent.composer.stopped_silence")]);
  await unmount();
});

void it("stops at 10 minutes, also without the live stream", async () => {
  const { view, unmount } = await mount();
  await startTake(view);
  recorders[0]!.speak();
  await tickTo(599_000);
  assert.equal(view.current!.state.kind, "rec");
  await tickTo(1_000);
  assert.equal(calls.length, 1);
  await React.act(async () => calls[0]!.reply.resolve(ok("long take")));
  assert.deepEqual(view.texts, ["long take"]);
  assert.deepEqual(view.notices, [msg("agent.composer.stopped_limit")]);
  await unmount();
});

void it("sends the recording when the stream fails before the first word", async () => {
  const { view, unmount } = await mount();
  const { socket } = await startLive(view);
  recorders[0]!.speak();
  await socket.say({ error_code: 402 });
  assert.equal(view.current!.state.kind, "rec", "the user keeps talking");
  await React.act(async () => view.current!.finish());
  assert.equal(calls.length, 1);
  await React.act(async () => calls[0]!.reply.resolve(ok("from the clip")));
  assert.deepEqual(view.texts, ["from the clip"]);
  assert.deepEqual(view.notices, []);
  await unmount();
});

void it("keeps the words when the stream fails in the middle", async () => {
  const { view, unmount } = await mount();
  const { stream, socket } = await startLive(view);
  await React.act(async () => socket.onopen!());
  await socket.words("Half a");
  await React.act(async () => socket.onclose!());
  assert.equal(view.current!.state.kind, "idle");
  assert.deepEqual(view.texts, ["Half a"]);
  assert.deepEqual(view.notices, [msg("agent.composer.stopped_connection")]);
  assert.ok(stream.track.stopped);
  await unmount();
});

void it("goes back to idle without a message when it heard no speech", async () => {
  const { view, unmount } = await mount();
  const { socket } = await startLive(view);
  await React.act(async () => socket.onopen!());
  await React.act(async () => view.current!.finish());
  await socket.say({ finished: true });
  assert.deepEqual(view.texts, []);
  assert.deepEqual(view.current!.state, { kind: "idle" });
  await unmount();
});

void it("an unmount during a take closes the live stream and drops its words", async () => {
  const { view, unmount } = await mount();
  const { socket } = await startLive(view);
  await React.act(async () => socket.onopen!());
  await socket.words("Never mind");
  await unmount();
  assert.ok(socket.closed);
  assert.deepEqual(view.texts, []);
});

void it("pauses for 10 seconds after three quick failures", async () => {
  const { view, unmount } = await mount();
  for (let i = 0; i < 3; i += 1) {
    await startTake(view);
    recorders.at(-1)!.speak();
    await React.act(async () => view.current!.finish());
    await React.act(async () => calls.at(-1)!.reply.resolve(refusal(502, "transcription.failed")));
    now += 1_000;
  }
  const asked = micPrompts.length;
  await React.act(async () => view.current!.start());
  assert.equal(micPrompts.length, asked, "the mic stays closed");
  assert.deepEqual(view.current!.state, {
    kind: "err",
    message: msg("agent.composer.dictation_paused"),
  });
  now += 10_000;
  await startTake(view);
  assert.equal(view.current!.state.kind, "rec");
  await unmount();
});

void it("shows the draft with the live words after it, the unsure ones dim", async () => {
  const { DictationDraft } = await import("./dictation-draft");
  const container = document.createElement("div");
  const root = createRoot(container);
  const render = (draft: string, final: string, partial: string) =>
    React.act(async () =>
      root.render(<DictationDraft draft={draft} live={{ final, partial }} placeholder="rec" />),
    );
  await render("", "", "");
  assert.equal(container.textContent, "rec");
  await render("Hello\n", " live ", "wor");
  assert.equal(container.textContent, "Hello live wor");
  assert.equal(container.querySelector("span.text-muted-foreground")!.textContent, "wor");
  await React.act(async () => root.unmount());
});

void it("records from the microphone that Settings names, and from the system's by default", async () => {
  const { DEFAULT_DEVICE_PREFS, setDevicePrefs } = await import("@/shared/lib/device-prefs");
  const ask = async () => {
    const { view, unmount } = await mount();
    await startTake(view);
    await unmount();
    return asked.at(-1);
  };
  try {
    assert.deepEqual(await ask(), { audio: true });
    setDevicePrefs({ microphone: "Desk mic" });
    assert.deepEqual(await ask(), { audio: { deviceId: { ideal: "id-1" } } });
    setDevicePrefs({ microphone: "Unplugged mic" });
    assert.deepEqual(await ask(), { audio: true });
  } finally {
    setDevicePrefs(DEFAULT_DEVICE_PREFS);
  }
});

const pressKey = (target: EventTarget, init: KeyboardEventInit) =>
  React.act(async () => {
    const { KeyboardEvent } = document.defaultView!;
    target.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init }));
  });

void it("Cmd/Ctrl+Shift+D starts and finishes a take, and Escape drops it", async () => {
  const composer = await mountComposer();
  const toggle = { key: "D", code: "KeyD", ctrlKey: true, shiftKey: true };
  const before = calls.length;
  let pageEscapes = 0;
  const onPageKey = (e: Event) => {
    if ((e as KeyboardEvent).key === "Escape") pageEscapes += 1;
  };
  document.addEventListener("keydown", onPageKey);
  try {
    await pressKey(document.body, toggle);
    await React.act(async () => micPrompts.at(-1)!.resolve(new FakeStream()));
    assert.ok(composer.button("agent.composer.record_finish"));
    pageEscapes = 0;
    await pressKey(document.body, { key: "Escape" });
    assert.equal(pageEscapes, 0);
    assert.ok(composer.button("agent.composer.record"));
    assert.equal(calls.length, before);

    await pressKey(document.body, toggle);
    await React.act(async () => micPrompts.at(-1)!.resolve(new FakeStream()));
    recorders.at(-1)!.speak();
    await pressKey(document.body, toggle);
    assert.equal(calls.length, before + 1);
    // An Escape with no take goes on to the page.
    await pressKey(document.body, { key: "Escape" });
    await pressKey(document.body, { key: "Escape" });
    assert.equal(pageEscapes, 1);
  } finally {
    document.removeEventListener("keydown", onPageKey);
    await composer.unmount();
  }
});

/** A composer whose host keeps the draft, a stash in memory and the chat's folder. */
async function mountStash(first: string) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const seen = { text: first, saved: [] as string[] };
  let take: "saved" | "full" = "saved";
  let openChat = (_key: number) => {};
  function Host() {
    const [chatKey, setChatKey] = React.useState(1);
    openChat = setChatKey;
    const [text, setText] = React.useState(first);
    const [entries, setEntries] = React.useState<StashedDraft[]>([]);
    React.useEffect(() => {
      seen.text = text;
      seen.saved = entries.map((entry) => entry.text);
    });
    return (
      <Composer
        chatKey={chatKey}
        value={text}
        onChange={(next) => setText(next)}
        onSubmit={() => {}}
        folderFiles={{ paths: [], refresh: () => {} }}
        stash={{
          entries,
          save: (draft) => {
            if (take === "saved") setEntries((all) => [{ id: `${all.length}`, ...draft }, ...all]);
            return take;
          },
          remove: (id) => setEntries((all) => all.filter((entry) => entry.id !== id)),
        }}
      />
    );
  }
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <UserPrefsProvider>
          <Host />
        </UserPrefsProvider>
      </LocaleProvider>,
    ),
  );
  const settle = () => React.act(() => new Promise<void>((r) => setTimeout(r, 50)));
  await settle();
  return {
    container,
    seen,
    refuse: () => (take = "full"),
    openChat: (key: number) => React.act(async () => openChat(key)),
    stashKey: async () => {
      await pressKey(container.querySelector(".ProseMirror")!, { key: "s", code: "KeyS", ctrlKey: true });
      await settle();
    },
    settle,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

void it("Cmd/Ctrl+S puts the draft aside and brings it back", async () => {
  const view = await mountStash("fix the parser");
  try {
    await view.stashKey();
    assert.deepEqual(view.seen, { text: "", saved: ["fix the parser"] });
    await view.stashKey();
    assert.deepEqual(view.seen, { text: "fix the parser", saved: [] });
    view.refuse();
    await view.stashKey();
    assert.deepEqual(view.seen, { text: "fix the parser", saved: [] });
  } finally {
    await view.unmount();
  }
});

async function dropFolder(container: HTMLElement, pathForFile: (file: File) => Promise<string | null>) {
  (window as unknown as { skynetDesktop?: unknown }).skynetDesktop = { pathForFile };
  const drop = new Event("drop", { bubbles: true, cancelable: true });
  const item = {
    kind: "file",
    getAsFile: () => ({ name: "my app" }),
    webkitGetAsEntry: () => ({ isDirectory: true }),
  };
  Object.assign(drop, { dataTransfer: { types: ["Files"], items: [item] } });
  await React.act(async () => void container.querySelector(".ProseMirror")!.parentElement!.dispatchEvent(drop));
}

void it("a dropped folder puts its path in the draft", async () => {
  const view = await mountStash("look at");
  try {
    await dropFolder(view.container, async (file) => `/work/${file.name}`);
    await view.settle();
    assert.equal(view.seen.text.trim(), 'look at @"/work/my app/"');
  } finally {
    Reflect.deleteProperty(window, "skynetDesktop");
    await view.unmount();
  }
});

void it("a dropped folder that Linux cannot open stays out of the draft, and the app says so", async () => {
  const said: string[] = [];
  const showError = toast.error;
  toast.error = ((text: unknown) => (said.push(String(text)), 1)) as typeof toast.error;
  const view = await mountStash("look at");
  try {
    await dropFolder(view.container, () => Promise.reject(new Error("Ubuntu does not see this path.")));
    await view.settle();
    assert.equal(view.seen.text, "look at");
    assert.deepEqual(said, [msg("shared.path.not_in_linux")]);
  } finally {
    toast.error = showError;
    Reflect.deleteProperty(window, "skynetDesktop");
    await view.unmount();
  }
});

void it("the path of a dropped folder does not go to another chat", async () => {
  const view = await mountStash("look at");
  try {
    let answer = (_path: string) => {};
    await dropFolder(view.container, () => new Promise((resolve) => (answer = resolve)));
    await view.openChat(2);
    await React.act(async () => answer("/work/my app"));
    await view.settle();
    assert.equal(view.seen.text, "look at");
  } finally {
    Reflect.deleteProperty(window, "skynetDesktop");
    await view.unmount();
  }
});

type Offline = { available: boolean; model: string; done?: number; total?: number };

/** Run as the desktop app's local mode. `states` are the answers of the status route, in order. */
async function offline(
  states: Offline[],
  run: (requests: Array<{ path: string; body: unknown }>) => Promise<void>,
) {
  const requests: Array<{ path: string; body: unknown }> = [];
  const hosted = globalThis.fetch;
  const env = dom.window as unknown as { __APP_ENV__?: object };
  const before = env.__APP_ENV__;
  env.__APP_ENV__ = { apiUrl: "http://127.0.0.1:8000", appVersion: "0", localMode: true };
  globalThis.fetch = async (url, init) => {
    const { pathname, search } = new URL(String(url));
    requests.push({
      path: `${init?.method ?? "GET"} ${pathname}${search}`,
      body: init?.body ? JSON.parse(String(init.body)) : undefined,
    });
    if (pathname.endsWith("/start")) {
      return Response.json({
        url: "ws://127.0.0.1:8000/local/dictation/stream",
        protocol: "local-dictation",
        model: "tinyasr",
        api_key: "once",
        max_seconds: 600,
      });
    }
    // The composer asks once with no language, to know if it can show the mic.
    if (search === "?language=") return Response.json({ available: true, languages: ["en"] });
    if (pathname.endsWith("/model")) return Response.json({});
    return Response.json(states.length > 1 ? states.shift() : states[0]);
  };
  try {
    await run(requests);
    assert.ok(
      requests.every(({ path }) => path.includes(" /local/dictation")),
      `only the local routes are called: ${JSON.stringify(requests)}`,
    );
    assert.equal(calls.length, 0, "no recording is sent");
  } finally {
    globalThis.fetch = hosted;
    env.__APP_ENV__ = before;
    dom.window.localStorage.clear();
  }
}

const READY = { available: true, model: "ready" };
const text = (key: string) => msg(key as MessageKey);
const message = (view: { current: Dictation | null }) => {
  const { state } = view.current!;
  return state.kind === "err" ? state.message : null;
};

void it("local mode streams to this computer and never to the hosted provider", async () => {
  await offline([READY], async (requests) => {
    const { view, unmount } = await mount();
    const { socket } = await startLive(view);
    await React.act(async () => socket.onopen!());
    assert.equal(socket.url, "ws://127.0.0.1:8000/local/dictation/stream");
    assert.deepEqual(socket.protocols, ["local-dictation", "once"]);
    assert.deepEqual(requests.at(-1), {
      path: "POST /local/dictation/start",
      body: { language: "en", skip_silence: true },
    });
    await socket.words("All local");
    await React.act(async () => view.current!.finish());
    await socket.say({ finished: true });
    assert.deepEqual(view.texts, ["All local"]);
    await unmount();
  });
});

void it("a model that takes audio gets the recording, with no model for dictation and no request", async () => {
  Object.assign(globalThis, { WebSocket: FakeSocket, AudioWorkletNode: FakeWorkletNode });
  await offline([{ available: false, model: "missing" }], async (requests) => {
    for (const [type, name] of [["audio/mp4", "recording.m4a"], ["audio/webm;codecs=opus", "recording.webm"]] as const) {
      FakeRecorder.only = type;
      const files: File[] = [];
      const { view, unmount } = await mount((file) => files.push(file));
      requests.length = 0;
      await startTake(view);
      recorders.at(-1)!.speak("my voice");
      await React.act(async () => view.current!.finish());
      assert.deepEqual(files.map((file) => [file.name, file.type]), [[name, type.split(";")[0]]]);
      assert.equal(await files[0]!.text(), "my voice");
      assert.equal(view.current!.state.kind, "idle");
      assert.equal(view.current!.available, true);
      assert.deepEqual(view.texts, []);
      assert.deepEqual(requests, []);
      await unmount();
    }
  });
});

void it("a raw take with no sound attaches nothing, and a discarded one neither", async () => {
  const files: File[] = [];
  const { view, unmount } = await mount((file) => files.push(file));
  await startTake(view);
  await React.act(async () => view.current!.finish());
  assert.equal(view.current!.state.kind, "err");
  await startTake(view);
  recorders.at(-1)!.speak();
  await React.act(async () => view.current!.discard());
  assert.deepEqual(files, []);
  await unmount();
});

void it("a model download that the user cancels ends the wait with no error", async () => {
  Object.assign(globalThis, { WebSocket: FakeSocket, AudioWorkletNode: FakeWorkletNode });
  await offline(
    [
      { available: true, model: "missing" },
      { available: true, model: "downloading", done: 1, total: 4 },
      { available: true, model: "missing" },
    ],
    async () => {
      const { view, unmount } = await mount();
      await React.act(async () => void view.current!.start());
      for (let i = 0; i < 40 && view.current!.starting; i++)
        await React.act(() => new Promise<void>((r) => setTimeout(r, 100)));
      assert.equal(view.current!.starting, false);
      assert.equal(view.current!.state.kind, "idle");
      assert.equal(micPrompts.length, 0);
      await unmount();
    },
  );
});

void it("local mode writes without hesitation sounds, until the user turns that off", async () => {
  const say = async (words: string) => {
    const { view, unmount } = await mount();
    const { socket } = await startLive(view);
    await React.act(async () => socket.onopen!());
    await socket.words(words);
    await React.act(async () => view.current!.finish());
    await socket.say({ finished: true });
    await unmount();
    return view.texts;
  };
  await offline([READY], async () => {
    assert.deepEqual(await say("um open the uh settings"), ["open the settings"]);
    setDevicePrefs({ removeHesitation: false });
    assert.deepEqual(await say("um open the uh settings"), ["um open the uh settings"]);
  });
});

void it("local mode sends the silence too, once the user turns the filter off", async () => {
  await offline([READY], async (requests) => {
    setDevicePrefs({ skipSilence: false });
    const { view, unmount } = await mount();
    const { socket } = await startLive(view);
    await React.act(async () => socket.onopen!());
    assert.deepEqual(requests.at(-1)!.body, { language: "en", skip_silence: false });
    await unmount();
  });
});

void it("local mode fails the take when the engine fails, and sends the audio nowhere", async () => {
  await offline([READY], async () => {
    const { view, unmount } = await mount();
    const { stream, socket } = await startLive(view);
    recorders[0]!.speak();
    await React.act(async () => socket.onopen!());
    await socket.say({ error_code: 500 });
    assert.equal(message(view), text("agent.composer.offline_failed"));
    assert.ok(stream.track.stopped);

    const second = await startLive(view);
    recorders.at(-1)!.speak();
    await React.act(async () => second.socket.onopen!());
    await React.act(async () => view.current!.finish());
    await React.act(async () => second.socket.onclose!());
    assert.equal(message(view), text("agent.composer.offline_failed"));

    const third = await startLive(view);
    await React.act(async () => third.socket.onopen!());
    await third.socket.words("Half a");
    await React.act(async () => third.socket.onclose!());
    assert.deepEqual(view.texts, ["Half a"]);
    assert.deepEqual(view.notices, [text("agent.composer.offline_stopped")]);
    await unmount();
  });
});

void it("the first take of a language downloads its model, and the mic stays closed", async () => {
  Object.assign(globalThis, { WebSocket: FakeSocket, AudioWorkletNode: FakeWorkletNode });
  const states = [
    { available: true, model: "missing" },
    { available: true, model: "downloading", done: 10, total: 40 },
    READY,
  ];
  await offline(states, async (requests) => {
    const { view, unmount } = await mount();
    await React.act(async () => void view.current!.start());
    await settle();
    assert.equal(view.current!.starting, true);
    await React.act(() => new Promise<void>((r) => setTimeout(r, 600)));
    assert.deepEqual(requests.find(({ path }) => path.startsWith("POST")), {
      path: "POST /local/dictation/model",
      body: { language: "en" },
    });
    assert.deepEqual(view.notices, [text("agent.composer.offline_ready")]);
    assert.equal(view.current!.starting, false);
    assert.equal(view.current!.state.kind, "idle");
    assert.equal(micPrompts.length, 0, "the mic does not open by itself");
    await unmount();
  });
});

void it("local mode says why no take can start, and never opens the mic for it", async () => {
  Object.assign(globalThis, { WebSocket: FakeSocket, AudioWorkletNode: FakeWorkletNode });
  for (const [state, key] of [
    [{ available: true, model: "unsupported" }, "agent.composer.offline_language"],
    [{ available: false, model: "missing" }, "agent.composer.offline_unavailable"],
    [{ available: true, model: "failed" }, "agent.composer.offline_download_failed"],
  ] as const) {
    await offline([state], async () => {
      const { view, unmount } = await mount();
      await React.act(async () => void view.current!.start());
      await settle();
      const shown = message(view);
      assert.equal(
        shown,
        key.endsWith("language") ? msg(key as MessageKey, { language: "English" }) : text(key),
      );
      assert.equal(micPrompts.length, 0);
      await unmount();
    });
  }
});

/** Run in local mode with the chat engine. `answer` gives the result of a speech method. */
async function withEngine(
  prefs: Parameters<typeof setDevicePrefs>[0],
  answer: (method: string, args: unknown[]) => unknown,
  run: (asked: Array<{ method: string; args: unknown[] }>) => Promise<void>,
  paired = false,
) {
  const asked: Array<{ method: string; args: unknown[] }> = [];
  const hosted = globalThis.fetch;
  const env = dom.window as unknown as { __APP_ENV__?: object };
  const before = env.__APP_ENV__;
  env.__APP_ENV__ = paired ? PAIRED_ENV : { apiUrl: "http://127.0.0.1:8000", appVersion: "0", localMode: true };
  const backend = pairedFetch(() => ({}));
  Object.assign(globalThis, {
    WebSocket: FakeSocket,
    AudioWorkletNode: FakeWorkletNode,
    AudioContext: FakeAudioContext,
    // Two channels, so the test sees that they become one.
    OfflineAudioContext: class {
      async decodeAudioData() {
        return { length: 2, numberOfChannels: 2, getChannelData: () => new Float32Array([0, 1]) };
      }
    },
  });
  FakeSocket.last = null;
  globalThis.fetch = async (url, init) => {
    if (paired) await backend.fetch(url, init);
    const pathname = new URL(String(url)).pathname.replace(/^\/_api/, "");
    if (pathname.startsWith("/local/dictation")) return Response.json(READY);
    const [, method] = pathname.split("/v1/speech/");
    if (!method) {
      assert.ok(pathname.startsWith("/local/engine"), `not a local route: ${pathname}`);
      return Response.json({ on: true, ready: true, state: "ready" });
    }
    const { args } = JSON.parse(String(init!.body)) as { args: unknown[] };
    asked.push({ method, args });
    const result = await answer(method, args);
    return result instanceof Response ? result : Response.json({ result: result ?? null });
  };
  setDevicePrefs(prefs);
  try {
    await run(asked);
    assert.equal(calls.length, 0, "Skynet's own cloud gets no recording");
    assert.deepEqual(backend.refused, []);
  } finally {
    globalThis.fetch = hosted;
    env.__APP_ENV__ = before;
    setDevicePrefs({ dictationSource: "", dictationCleanUp: false, dictationRouterModel: "" });
    dom.window.localStorage.clear();
  }
}
const engineRefusal = (status: number, reason: string) =>
  Response.json({ code: "refused", message: "no", reason }, { status });
const KEYS = { openai: true, xai: true, openrouter: true, elevenlabs: false };
const LIVE_ENGINE = {
  kind: "ready",
  models: [{ id: "live", active: true, state: "installed", live: true }],
};
/** Say one thing into the recorder and end the take. */
async function sayAndFinish(view: { current: Dictation | null }) {
  await startTake(view);
  recorders.at(-1)!.speak("my voice");
  await React.act(async () => view.current!.finish());
  await settle();
}

void it("a chosen company gets the whole recording at the end, by its name, and no live stream", async () => {
  await withEngine(
    { dictationSource: "openrouter", dictationRouterModel: "maker/ears" },
    (method) => (method === "keys" ? KEYS : { text: "Company words" }),
    async (asked) => {
      const { view, unmount } = await mount();
      await sayAndFinish(view);
      assert.deepEqual(view.texts, ["Company words"]);
      assert.deepEqual(asked.map(({ method }) => method), ["keys", "transcribe"]);
      const [sent] = asked[1]!.args as [{ by: string; model: string; data: string }];
      assert.equal(sent.by, "openrouter");
      assert.equal(sent.model, "maker/ears");
      assert.equal(atob(sent.data).length, 4, "two samples of one channel");
      assert.equal(FakeSocket.last, null);
      await unmount();
    },
  );
});

void it("a company with no key says so before the microphone opens", async () => {
  await withEngine(
    { dictationSource: "elevenlabs" },
    () => KEYS,
    async (asked) => {
      const { view, unmount } = await mount();
      const prompts = micPrompts.length;
      await React.act(async () => void view.current!.start());
      await settle();
      assert.equal(message(view), text("agent.composer.speech_key_missing"));
      assert.equal(micPrompts.length, prompts);
      assert.deepEqual(asked.map(({ method }) => method), ["keys"]);
      await unmount();
    },
  );
});

void it("a refused key is said, and no words arrive", async () => {
  await withEngine(
    { dictationSource: "openai" },
    (method) => (method === "keys" ? KEYS : engineRefusal(409, "rejected-key")),
    async () => {
      const { view, unmount } = await mount();
      await sayAndFinish(view);
      assert.equal(message(view), text("agent.composer.speech_key_rejected"));
      assert.deepEqual(view.texts, []);
      await unmount();
    },
  );
});

void it("words of a take that the user threw away never arrive", async () => {
  const late = deferred<object>();
  await withEngine(
    { dictationSource: "openai" },
    (method) => (method === "keys" ? KEYS : late.promise),
    async () => {
      const { view, unmount } = await mount();
      await sayAndFinish(view);
      await React.act(async () => view.current!.discard());
      late.resolve({ text: "Too late" });
      await settle();
      assert.deepEqual(view.texts, []);
      await unmount();
    },
  );
});

void it("the engine's live model writes while the user talks", async () => {
  await withEngine(
    { dictationSource: "engine" },
    (method) =>
      ({
        engine: LIVE_ENGINE,
        startLive: { id: "take" },
        sendLive: { committed: "Hello", tentative: " wor" },
        finishLive: { text: "Hello world" },
      })[method],
    async (asked) => {
      const { view, unmount } = await mount();
      await startTake(view);
      await settle();
      recorders.at(-1)!.speak("my voice");
      await React.act(async () => {
        for (let block = 0; block < 5; block += 1) FakeWorkletNode.last!.speak();
      });
      await settle();
      assert.ok(asked.some(({ method }) => method === "sendLive"));
      await React.act(async () => view.current!.finish());
      await settle();
      assert.deepEqual(view.texts, ["Hello world"]);
      assert.ok(!asked.some(({ method }) => method === "transcribe"));
      assert.equal(FakeSocket.last, null);
      await unmount();
    },
  );
});

void it("a paired browser writes with the engine of the computer, and only on a secure page", async () => {
  const { window: page } = dom;
  for (const isSecureContext of [true, false]) {
    Object.defineProperty(page, "isSecureContext", { configurable: true, value: isSecureContext });
    await withEngine(
      { dictationSource: "" },
      (method) =>
        ({
          engine: { ...LIVE_ENGINE, models: [{ id: "whole", active: true, state: "installed", live: false }] },
          transcribe: { text: "Hello world" },
        })[method],
      async (asked) => {
        const { view, unmount } = await mount();
        assert.equal(view.current!.available, isSecureContext);
        if (isSecureContext) {
          await sayAndFinish(view);
          assert.deepEqual(view.texts, ["Hello world"]);
          assert.ok(asked.some(({ method }) => method === "transcribe"));
        }
        await unmount();
      },
      true,
    );
  }
  Reflect.deleteProperty(page, "isSecureContext");
});

void it("a live take that breaks is written from the whole recording", async () => {
  await withEngine(
    { dictationSource: "engine" },
    (method) =>
      ({
        engine: LIVE_ENGINE,
        startLive: { id: "take" },
        sendLive: engineRefusal(409, "stream_ended"),
        transcribe: { text: "From the recording" },
      })[method],
    async () => {
      const { view, unmount } = await mount();
      await startTake(view);
      await settle();
      recorders.at(-1)!.speak("my voice");
      await React.act(async () => {
        for (let block = 0; block < 5; block += 1) FakeWorkletNode.last!.speak();
      });
      await settle();
      await React.act(async () => view.current!.finish());
      await settle();
      assert.deepEqual(view.texts, ["From the recording"]);
      await unmount();
    },
  );
});

void it("a text model corrects the words only when that is on, and a failure keeps them", async () => {
  let works = true;
  const answer = (method: string) =>
    method === "keys"
      ? KEYS
      : method === "transcribe"
        ? { text: "two sorry three" }
        : works
          ? { text: "Three." }
          : engineRefusal(503, "unavailable");
  await withEngine({ dictationSource: "openai" }, answer, async (asked) => {
    const { view, unmount } = await mount();
    await sayAndFinish(view);
    assert.ok(!asked.some(({ method }) => method === "cleanUp"));
    setDevicePrefs({ dictationCleanUp: true });
    await sayAndFinish(view);
    works = false;
    await sayAndFinish(view);
    assert.deepEqual(view.texts, ["two sorry three", "Three.", "two sorry three"]);
    assert.deepEqual(view.notices, [text("agent.composer.clean_up_failed")]);
    await unmount();
  });
});

void it("a live take that the user throws away ends in the engine too", async () => {
  await withEngine(
    { dictationSource: "engine" },
    (method) => ({ engine: LIVE_ENGINE, startLive: { id: "take" }, sendLive: { committed: "", tentative: "" } })[method],
    async (asked) => {
      const { view, unmount } = await mount();
      await startTake(view);
      await settle();
      await React.act(async () => view.current!.discard());
      await settle();
      assert.deepEqual(asked.filter(({ method }) => method === "stopLive"), [{ method: "stopLive", args: ["take"] }]);
      assert.ok(!asked.some(({ method }) => method === "finishLive" || method === "transcribe"));
      assert.deepEqual(view.texts, []);
      await unmount();
    },
  );
});
