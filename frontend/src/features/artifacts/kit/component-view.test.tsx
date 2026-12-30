/*
 * node --test cannot load .tsx, so this runs through jiti (schema.test.ts spawns
 * it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, describe, it, mock } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { act } from "react";

import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
// The classic JSX transform the test loader applies reads a global React.
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  CustomEvent: dom.window.CustomEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  Node: dom.window.Node,
  Element: dom.window.Element,
  IS_REACT_ACT_ENVIRONMENT: true,
  // No test here should reach the network.
  fetch: () => new Promise<Response>(() => {}),
});
after(() => dom.window.close());
// The real Hebrew catalog, so the error text carries its path and name.
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("he");

const { createRoot } = await import("react-dom/client");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { setClientLocale } = await import("@/shared/lib/runtime-locale");
const { ARTIFACT_BUDGET_EVENT } = await import("../lib/bridge-protocol");
const { ComponentView } = await import("./ComponentView");
const { defaultLabelingView } = await import("./default-labeling-view");
const { ARTIFACT_DATA_EVENT } = await import("./use-dataset-rows");
const { ArtifactPreview } = await import("../components/renderers");

// A right-to-left row value, built from code points because the lint rule keeps Hebrew literals out of code.
const HEBREW_ROW = String.fromCodePoint(0x05e9, 0x05d5, 0x05e8, 0x05d4, 0x20, 0x05d2);

type Row = { id: number; rev: string; values: Record<string, unknown> };

/** A fake bridge over an in-memory dataset; each test changes what it needs. */
function fakeApi(initial: Row[]) {
  const rows = initial.map((r) => ({ ...r, values: { ...r.values } }));
  const api = {
    rows,
    reads: 0,
    writes: [] as Array<Array<{ id: number; rev: string; values: Record<string, unknown> }>>,
    calls: [] as Array<{ model: string; prompt: string }>,
    readError: null as unknown,
    writeError: null as unknown,
    modelAnswer: (_prompt: string): Promise<unknown> => Promise.resolve({ text: "{}", spent_cents: 1, cap_cents: 100 }),
    dataRead: async (_id: string, params: { limit: number; offset: number }) => {
      api.reads += 1;
      if (api.readError) throw api.readError;
      return {
        dataset_id: "d1",
        columns: ["text", "label", "label_reason"],
        rows: rows.slice(params.offset, params.offset + params.limit).map((r) => ({ ...r, values: { ...r.values } })),
        total: rows.length,
        offset: params.offset,
        limit: params.limit,
      };
    },
    writeColumns: async (_id: string, writes: Array<{ id: number; rev: string; values: Record<string, unknown> }>) => {
      api.writes.push(writes);
      if (api.writeError) {
        const error = api.writeError;
        api.writeError = null;
        throw error;
      }
      const revs: Record<string, string> = {};
      for (const w of writes) {
        const row = rows.find((r) => r.id === w.id)!;
        assert.equal(w.rev, row.rev, "a write sends the row's latest revision");
        Object.assign(row.values, w.values);
        row.rev = `${row.rev}+`;
        revs[String(w.id)] = row.rev;
      }
      return { written: writes.length, columns: [], created_columns: [], revs };
    },
    modelCall: async (_id: string, params: { model: string; prompt: string }) => {
      api.calls.push(params);
      return api.modelAnswer(params.prompt);
    },
  };
  return api;
}

const ROWS: Row[] = [
  { id: 1, rev: "r1", values: { text: "first row", label: null } },
  { id: 2, rev: "r2", values: { text: "second row", label: null } },
  { id: 3, rev: "r3", values: { text: HEBREW_ROW, label: null } },
];

const VIEW = JSON.stringify(
  defaultLabelingView({ labels: ["spam", "ham"], reasonColumn: "label_reason", model: "m1" }),
);

async function settle() {
  for (let i = 0; i < 5; i++) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

async function mount(api: ReturnType<typeof fakeApi>, content = VIEW, onError: (m: string) => void = () => {}) {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(<ComponentView content={content} title="Labels" artifactId="a1" onError={onError} api={api} />);
  });
  await settle();
  return {
    host,
    unmount: () => {
      act(() => root.unmount());
      host.remove();
    },
  };
}

const text = (host: HTMLElement) => host.textContent ?? "";
const button = (host: HTMLElement, label: string) => {
  const found = [...host.querySelectorAll("button")].find((b) => b.textContent?.includes(label));
  assert.ok(found, `button "${label}"`);
  return found;
};
async function click(el: HTMLElement) {
  await act(async () => {
    el.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  });
  await settle();
}
async function press(host: HTMLElement, key: string, target?: Element) {
  const el = target ?? host.querySelector('[role="region"]')!;
  await act(async () => {
    el.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
  });
  await settle();
}
async function type(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
  await act(async () => {
    setter.call(input, value);
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}
const shownRow = (host: HTMLElement) => host.querySelector("section dl dd")?.textContent ?? "";

void it("a bad view sends its error, with the path and the name, to the pane's notice", async () => {
  const errors: string[] = [];
  const api = fakeApi(ROWS);
  const view = await mount(api, JSON.stringify({ children: [{ type: "chart" }] }), (m) => errors.push(m));
  assert.equal(errors.length, 1);
  assert.match(errors[0]!, /chart/);
  assert.match(errors[0]!, /\$\.children\[0\]\.type/);
  assert.ok(text(view.host).includes(msg("artifacts.kit.view_error")));
  assert.equal(api.reads, 0, "a bad view reads no rows");
  view.unmount();
});

void it("the preview draws a component view with the kit, not a frame", async () => {
  const host = document.createElement("div");
  const root = createRoot(host);
  await act(async () => {
    root.render(<ArtifactPreview kind="component_view" content="{" title="T" onError={() => {}} />);
  });
  assert.equal(host.querySelector("iframe"), null);
  assert.ok(text(host).includes(msg("artifacts.kit.view_error")));
  act(() => root.unmount());
});

void it("a choice saves at once with the row's revision and the progress counts it", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  assert.equal(shownRow(view.host), "first row");
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.progress.count", { done: 0, total: 3 })));
  await click(button(view.host, "ham"));
  assert.deepEqual(api.writes, [[{ id: 1, rev: "r1", values: { label: "ham" } }]]);
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.progress.count", { done: 1, total: 3 })));
  assert.equal(button(view.host, "ham").getAttribute("aria-pressed"), "true");
  // The next save of the row uses the new revision.
  await click(button(view.host, "spam"));
  assert.deepEqual(api.writes[1], [{ id: 1, rev: "r1+", values: { label: "spam" } }]);
  view.unmount();
});

void it("a failed save shows its error on the row and keeps the value for a retry", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.writeError = { status: 500, code: "x" };
  await click(button(view.host, "spam"));
  const alert = view.host.querySelector('[role="alert"]');
  assert.ok(alert?.textContent?.includes(msg("artifacts.kit.save.failed")));
  assert.equal(button(view.host, "spam").getAttribute("aria-pressed"), "true", "the value stays on screen");
  await click(button(view.host, msg("artifacts.retry")));
  assert.equal(api.writes.length, 2);
  assert.equal(api.rows[0]!.values.label, "spam");
  assert.equal(view.host.querySelector('[role="alert"]'), null);
  view.unmount();
});

void it("a conflict takes the new revision, so keeping my value writes over it", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.rows[0]!.rev = "r9";
  api.rows[0]!.values.label = "ham";
  api.writeError = {
    status: 409,
    code: "artifacts.bridge.conflict",
    params: { row_id: 1, rev: "r9", current: { text: "first row", label: "ham" } },
  };
  await click(button(view.host, "spam"));
  assert.ok(text(view.host).includes(msg("artifacts.kit.save.conflict")));
  assert.equal(button(view.host, "ham").getAttribute("aria-pressed"), "true", "the row shows the other value");
  await click(button(view.host, msg("artifacts.kit.save.keep_mine")));
  assert.deepEqual(api.writes[1], [{ id: 1, rev: "r9", values: { label: "spam" } }]);
  view.unmount();
});

void it("the view writes more than one column: typed text saves on Enter, which moves on", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  const input = view.host.querySelector<HTMLInputElement>('input[type="text"]')!;
  assert.ok(input.closest("label")?.textContent?.includes("label_reason"), "the field has an accessible name");
  await type(input, "looks like spam");
  assert.equal(api.writes.length, 0, "typing alone does not save");
  await press(view.host, "Enter", input);
  assert.deepEqual(api.writes, [[{ id: 1, rev: "r1", values: { label_reason: "looks like spam" } }]]);
  assert.equal(shownRow(view.host), "second row");
  view.unmount();
});

void it("number keys pick a label; in Hebrew the left arrow and J go to the next row", async () => {
  setClientLocale("he");
  const api = fakeApi(ROWS);
  const view = await mount(api);
  await press(view.host, "2");
  assert.deepEqual(api.writes[0], [{ id: 1, rev: "r1", values: { label: "ham" } }]);
  await press(view.host, "ArrowLeft");
  assert.equal(shownRow(view.host), "second row");
  await press(view.host, "j");
  assert.equal(shownRow(view.host), HEBREW_ROW);
  await press(view.host, "ArrowRight");
  assert.equal(shownRow(view.host), "second row");
  await press(view.host, "k");
  assert.equal(shownRow(view.host), "first row");
  // Keys typed in a field stay in the field.
  await press(view.host, "1", view.host.querySelector('input[type="search"]')!);
  assert.equal(api.writes.length, 1);
  view.unmount();
});

void it("in English the right arrow goes to the next row", async () => {
  setClientLocale("en");
  const api = fakeApi(ROWS);
  const view = await mount(api);
  await press(view.host, "ArrowRight");
  assert.equal(shownRow(view.host), "second row");
  await press(view.host, "ArrowLeft");
  assert.equal(shownRow(view.host), "first row");
  view.unmount();
  setClientLocale("he");
});

void it("the not-labeled filter keeps the current row until the user moves on", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  const filter = [...view.host.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')][0]!;
  await click(filter);
  await press(view.host, "1");
  assert.equal(shownRow(view.host), "first row", "the labeled row stays while it is current");
  await press(view.host, "j");
  assert.equal(shownRow(view.host), "second row");
  await press(view.host, "k");
  assert.equal(shownRow(view.host), "second row", "the labeled row left the filtered list");
  view.unmount();
});

void it("the rows read again on focus and on a data notification", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  const before = api.reads;
  api.rows[1]!.values.label = "spam";
  await act(async () => {
    window.dispatchEvent(new dom.window.Event("focus"));
  });
  await settle();
  assert.equal(api.reads, before + 1);
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.progress.count", { done: 1, total: 3 })));
  await act(async () => {
    window.dispatchEvent(new dom.window.CustomEvent(ARTIFACT_DATA_EVENT, { detail: { artifactId: "other" } }));
  });
  await settle();
  assert.equal(api.reads, before + 1, "another artifact's notification is ignored");
  await act(async () => {
    window.dispatchEvent(new dom.window.CustomEvent(ARTIFACT_DATA_EVENT, { detail: { artifactId: "a1" } }));
  });
  await settle();
  assert.equal(api.reads, before + 2);
  view.unmount();
});

void it("shows the states: no dataset, empty dataset, load error and all labeled", async () => {
  const none = fakeApi(ROWS);
  none.readError = { status: 409, code: "artifacts.bridge.no_dataset" };
  let view = await mount(none);
  assert.ok(text(view.host).includes(msg("artifacts.kit.no_dataset")));
  assert.ok(button(view.host, msg("artifacts.kit.pick_dataset")));
  view.unmount();

  view = await mount(fakeApi([]));
  assert.ok(text(view.host).includes(msg("artifacts.kit.empty")));
  view.unmount();

  const broken = fakeApi(ROWS);
  broken.readError = { status: 500 };
  view = await mount(broken);
  assert.ok(text(view.host).includes(msg("artifacts.kit.load_failed")));
  view.unmount();

  view = await mount(fakeApi(ROWS.map((r) => ({ ...r, values: { ...r.values, label: "spam" } }))));
  assert.ok(text(view.host).includes(msg("artifacts.kit.progress.all_done")));
  view.unmount();
});

void it("AI help suggests a label through model.call and saves only on accept", async () => {
  const api = fakeApi(ROWS);
  api.modelAnswer = () => Promise.resolve({ text: 'Answer: {"label": "spam", "label_reason": "ads"}', spent_cents: 1, cap_cents: 50 });
  const view = await mount(api);
  await click(button(view.host, msg("artifacts.kit.ai.suggest")));
  assert.equal(api.calls[0]?.model, "m1");
  assert.match(api.calls[0]!.prompt, /first row/);
  assert.equal(api.writes.length, 0, "a suggestion does not save by itself");
  await click(button(view.host, msg("artifacts.kit.ai.accept")));
  assert.deepEqual(api.writes, [[{ id: 1, rev: "r1", values: { label: "spam", label_reason: "ads" } }]]);
  view.unmount();
});

void it("a model call that needs a budget asks the chat once and says so in the panel", async () => {
  const api = fakeApi(ROWS);
  api.modelAnswer = () =>
    Promise.reject({
      status: 402,
      code: "artifacts.bridge.budget_needed",
      params: { default_cap_cents: 500, estimate: { low_cents: 1, high_cents: 2, byok: false } },
    });
  const asked: unknown[] = [];
  const listen = (event: Event) => asked.push((event as CustomEvent).detail);
  window.addEventListener(ARTIFACT_BUDGET_EVENT, listen);
  const view = await mount(api);
  await click(button(view.host, msg("artifacts.kit.ai.suggest")));
  await click(button(view.host, msg("artifacts.kit.ai.suggest")));
  window.removeEventListener(ARTIFACT_BUDGET_EVENT, listen);
  assert.equal(asked.length, 1, "one open question at a time");
  const detail = asked[0] as { kind: string; defaultCapCents: number; artifactId: string };
  assert.equal(detail.kind, "budget_needed");
  assert.equal(detail.defaultCapCents, 500);
  assert.equal(detail.artifactId, "a1");
  assert.ok(text(view.host).includes(msg("artifacts.kit.model.budget_needed")));
  view.unmount();
});

void it("the judge tests its prompt on labeled rows and shows the agreement rate", async () => {
  const api = fakeApi([
    { id: 1, rev: "r1", values: { text: "a", label: "spam" } },
    { id: 2, rev: "r2", values: { text: "b", label: "ham" } },
    { id: 3, rev: "r3", values: { text: "c", label: null } },
  ]);
  api.modelAnswer = () => Promise.resolve({ text: '{"label": "spam"}', spent_cents: 1, cap_cents: 50 });
  const view = await mount(api);
  const judge = view.host.querySelector(`section[aria-label="${msg("artifacts.kit.judge.title")}"]`)!;
  assert.equal(judge.querySelectorAll("button").length, 1, "only the test button: no run on all rows before background jobs");
  await click(button(view.host, formatMsg("artifacts.kit.judge.test", { n: 2 })));
  assert.equal(api.calls.length, 2);
  assert.ok(
    text(view.host).includes(formatMsg("artifacts.kit.judge.agreement", { percent: 50, agreed: 1, total: 2 })),
  );
  view.unmount();
});

const { suggestionPrompt } = await import("./AiHelpPanel");

const NUMBER_VIEW = JSON.stringify(
  defaultLabelingView({ labels: ["spam", "ham"], reasonColumn: "label_reason", confidenceColumn: "score" }),
);
const numberInput = (host: HTMLElement) => host.querySelector<HTMLInputElement>('input[inputmode="decimal"]')!;
async function blur(input: HTMLInputElement) {
  await act(async () => {
    input.dispatchEvent(new dom.window.FocusEvent("focusout", { bubbles: true }));
  });
  await settle();
}

void it("a failed save on a row the user left shows a banner, and its retry saves it", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.writeError = { status: 500, code: "x" };
  await click(button(view.host, "spam"));
  await press(view.host, "j");
  assert.equal(shownRow(view.host), "second row");
  const banner = view.host.querySelector('[role="alert"]');
  assert.ok(banner?.textContent?.includes(formatMsg("artifacts.kit.save.failed_rows", { n: 1 })));
  await click(button(banner as HTMLElement, msg("artifacts.retry")));
  assert.equal(api.rows[0]!.values.label, "spam");
  assert.equal(view.host.querySelector('[role="alert"]'), null);
  view.unmount();
});

void it("a number that is not valid keeps the user on the row and saves nothing", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api, NUMBER_VIEW);
  await type(numberInput(view.host), "5");
  await press(view.host, "j");
  assert.equal(shownRow(view.host), "first row");
  assert.equal(api.writes.length, 0);
  assert.equal(numberInput(view.host).value, "5", "the typed text stays");
  assert.equal(numberInput(view.host).getAttribute("aria-invalid"), "true");
  view.unmount();
});

void it("partial number input such as '-' does not clear the saved value", async () => {
  const api = fakeApi(ROWS.map((r) => ({ ...r, values: { ...r.values, score: 0.5 } })));
  const view = await mount(api, NUMBER_VIEW);
  await type(numberInput(view.host), "-");
  assert.equal(numberInput(view.host).value, "-");
  await blur(numberInput(view.host));
  assert.equal(api.writes.length, 0, "the partial text does not save as an empty cell");
  assert.equal(api.rows[0]!.values.score, 0.5);
  view.unmount();
});

void it("confirm saves the typed text once and moves on; on the last row it saves once and stays", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  await type(view.host.querySelector<HTMLInputElement>('input[type="text"]')!, "why");
  await click(button(view.host, msg("artifacts.kit.confirm")));
  assert.equal(api.writes.length, 1);
  assert.equal(shownRow(view.host), "second row");
  await press(view.host, "j");
  await type(view.host.querySelector<HTMLInputElement>('input[type="text"]')!, "last");
  await click(button(view.host, msg("artifacts.kit.confirm")));
  assert.equal(api.writes.length, 2);
  assert.equal(shownRow(view.host), HEBREW_ROW);
  view.unmount();
});

void it("the view keys still work while a choice or a move button has focus", async () => {
  setClientLocale("en");
  const api = fakeApi(ROWS);
  const view = await mount(api);
  await press(view.host, "2", button(view.host, "spam"));
  assert.deepEqual(api.writes[0], [{ id: 1, rev: "r1", values: { label: "ham" } }]);
  await press(view.host, "j", button(view.host, msg("artifacts.kit.next")));
  assert.equal(shownRow(view.host), "second row");
  await press(view.host, "ArrowLeft", button(view.host, msg("artifacts.kit.previous")));
  assert.equal(shownRow(view.host), "first row");
  // Enter on a button is the button's own click, not a confirm.
  await press(view.host, "Enter", button(view.host, msg("artifacts.kit.previous")));
  assert.equal(shownRow(view.host), "first row");
  view.unmount();
  setClientLocale("he");
});

void it("a read that began before a save does not undo the save, and the next save uses the new revision", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  const read = api.dataRead;
  let release!: () => void;
  const gate = new Promise<void>((resolve) => (release = resolve));
  api.dataRead = async (id, params) => {
    // The read takes its rows now, before the save, and answers after it.
    const page = await read(id, params);
    await gate;
    return page;
  };
  const before = api.reads;
  await act(async () => {
    window.dispatchEvent(new dom.window.Event("focus"));
  });
  await click(button(view.host, "spam"));
  assert.equal(api.rows[0]!.values.label, "spam");
  release();
  await settle();
  assert.equal(api.reads, before + 1, "one read, no loop");
  assert.equal(button(view.host, "spam").getAttribute("aria-pressed"), "true", "the stale read keeps the saved value");
  api.dataRead = read;
  await click(button(view.host, "ham"));
  assert.deepEqual(api.writes.at(-1), [{ id: 1, rev: "r1+", values: { label: "ham" } }]);
  view.unmount();
});

void it("a conflict with no revision says the row is gone and offers no retry", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.writeError = { status: 409, code: "artifacts.bridge.conflict", params: { row_id: 1, rev: null, current: null } };
  await click(button(view.host, "spam"));
  assert.ok(text(view.host).includes(msg("artifacts.kit.save.gone")));
  assert.equal(
    [...view.host.querySelectorAll("button")].some((b) => b.textContent === msg("artifacts.retry")),
    false,
  );
  view.unmount();
});

void it("a late AI answer for an older question does not replace the latest one", async () => {
  const api = fakeApi(ROWS);
  const answers: Array<(value: unknown) => void> = [];
  api.modelAnswer = () => new Promise((resolve) => answers.push(resolve));
  const view = await mount(api);
  await click(button(view.host, msg("artifacts.kit.ai.suggest")));
  await press(view.host, "j");
  await click(button(view.host, msg("artifacts.kit.ai.suggest")));
  await act(async () => answers[1]!({ text: '{"label": "ham"}', spent_cents: 1, cap_cents: 50 }));
  await settle();
  await act(async () => answers[0]!({ text: '{"label": "spam"}', spent_cents: 1, cap_cents: 50 }));
  await settle();
  await click(button(view.host, msg("artifacts.kit.ai.accept")));
  assert.deepEqual(api.writes, [[{ id: 2, rev: "r2", values: { label: "ham" } }]]);
  view.unmount();
});

void it("a search that leaves out the current row moves to the first row it keeps", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  await type(view.host.querySelector<HTMLInputElement>('input[type="search"]')!, "second");
  await settle();
  assert.equal(shownRow(view.host), "second row");
  view.unmount();
});

void it("the judge prompt leaves out the columns of the other controls", async () => {
  const api = fakeApi([
    { id: 1, rev: "r1", values: { text: "a", label: "spam", label_reason: "hidden-reason" } },
    { id: 2, rev: "r2", values: { text: "b", label: "ham", label_reason: "hidden-reason" } },
  ]);
  api.modelAnswer = () => Promise.resolve({ text: '{"label": "spam"}', spent_cents: 1, cap_cents: 50 });
  const view = await mount(api);
  await click(button(view.host, formatMsg("artifacts.kit.judge.test", { n: 2 })));
  assert.equal(api.calls.length, 2);
  for (const call of api.calls) assert.doesNotMatch(call.prompt, /hidden-reason/);
  view.unmount();
});

void it("the AI prompt stays under the bridge's prompt limit for a very large row", () => {
  const values = Object.fromEntries(Array.from({ length: 100 }, (_, i) => [`c${i}`, "\"".repeat(5_000)]));
  const prompt = suggestionPrompt({ id: 1, rev: "r", values }, [{ column: "label", control: "single", options: ["a"] }], "g".repeat(20_000));
  assert.ok(prompt !== null && prompt.length < 100_000, `prompt length ${prompt?.length}`);
});

void it("Enter on a focused choice is the choice's own click: the view does not move or cancel it", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  const choice = button(view.host, "spam");
  const event = new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true });
  await act(async () => {
    choice.dispatchEvent(event);
  });
  await settle();
  assert.equal(event.defaultPrevented, false, "the browser still clicks the button");
  assert.equal(shownRow(view.host), "first row");
  view.unmount();
});

void it("typed text stays with its row when a search moves to another row", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api, NUMBER_VIEW);
  await type(numberInput(view.host), "5");
  const search = view.host.querySelector<HTMLInputElement>('input[type="search"]')!;
  await type(search, "second");
  await settle();
  assert.equal(shownRow(view.host), "second row");
  assert.equal(numberInput(view.host).value, "", "row A's text does not show on row B");
  await type(search, "");
  await press(view.host, "k");
  assert.equal(shownRow(view.host), "first row");
  assert.equal(numberInput(view.host).value, "5", "row A keeps its typed text");
  assert.equal(api.writes.length, 0);
  view.unmount();
});

void it("the judge test stops when the view closes", async () => {
  const api = fakeApi([
    { id: 1, rev: "r1", values: { text: "a", label: "spam" } },
    { id: 2, rev: "r2", values: { text: "b", label: "ham" } },
  ]);
  const answers: Array<(value: unknown) => void> = [];
  api.modelAnswer = () => new Promise((resolve) => answers.push(resolve));
  const view = await mount(api);
  await click(button(view.host, formatMsg("artifacts.kit.judge.test", { n: 2 })));
  assert.equal(api.calls.length, 1);
  view.unmount();
  answers[0]!({ text: '{"label": "spam"}', spent_cents: 1, cap_cents: 50 });
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(api.calls.length, 1, "no paid call after the view closes");
});

void it("a control on a column named like an object member works", async () => {
  const api = fakeApi(ROWS.map((r) => ({ ...r, values: { ...r.values, toString: null } })));
  const content = JSON.stringify({
    label_column: "toString",
    children: [{ type: "row_viewer" }, { type: "label_controls", controls: [{ column: "toString", control: "single", options: ["a", "b"] }] }],
  });
  const view = await mount(api, content);
  await press(view.host, "j");
  assert.equal(shownRow(view.host), "second row");
  await press(view.host, "1");
  assert.deepEqual(api.writes[0], [{ id: 2, rev: "r2", values: { toString: "a" } }]);
  view.unmount();
});

void it("a save queued behind a conflict waits for the user's choice", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  const write = api.writeColumns;
  let release!: () => void;
  const gate = new Promise<void>((resolve) => (release = resolve));
  let first = true;
  api.writeColumns = async (id, writes) => {
    if (!first) return write(id, writes);
    first = false;
    api.writes.push(writes);
    await gate;
    api.rows[0]!.rev = "r9";
    api.rows[0]!.values.label = "agent";
    throw { status: 409, code: "artifacts.bridge.conflict", params: { row_id: 1, rev: "r9", current: { text: "first row", label: "agent" } } };
  };
  await click(button(view.host, "spam"));
  await click(button(view.host, "ham"));
  release();
  await settle();
  assert.equal(api.writes.length, 1, "the queued save does not write over the other change");
  assert.equal(api.rows[0]!.values.label, "agent");
  assert.ok(text(view.host).includes(msg("artifacts.kit.save.conflict")));
  await click(button(view.host, msg("artifacts.kit.save.keep_mine")));
  assert.deepEqual(api.writes.at(-1), [{ id: 1, rev: "r9", values: { label: "ham" } }]);
  view.unmount();
});

void it("loads a row image only after a click, and only from https", async () => {
  const view = JSON.parse(VIEW) as { children: Array<{ type: string }> };
  view.children = view.children.map((node) =>
    node.type === "row_viewer"
      ? { type: "row_viewer", fields: [{ column: "text" }, { column: "pic", format: "image_url" }] }
      : node,
  );
  const api = fakeApi([
    { id: 1, rev: "r1", values: { text: "a", pic: "https://img.example/cat.png", label: null } },
    { id: 2, rev: "r2", values: { text: "b", pic: "http://img.example/dog.png", label: null } },
  ]);
  const shown = await mount(api, JSON.stringify(view));
  assert.ok(!shown.host.querySelector("img"), "no image request");
  const load = formatMsg("artifacts.kit.row.load_image", { host: "img.example" });
  await click(button(shown.host, load));
  assert.equal(shown.host.querySelector("img")?.getAttribute("src"), "https://img.example/cat.png");
  await press(shown.host, "j");
  assert.ok(!shown.host.querySelector("img"), "no image request");
  assert.ok(text(shown.host).includes(msg("artifacts.kit.row.bad_image")));
  assert.ok(!text(shown.host).includes(load));
  shown.unmount();
});

void it("closing the view saves typed text and still sends a queued save", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  const write = api.writeColumns;
  let release!: () => void;
  const gate = new Promise<void>((resolve) => (release = resolve));
  let first = true;
  api.writeColumns = async (id, writes) => {
    if (first) {
      first = false;
      await gate;
    }
    return write(id, writes);
  };
  await click(button(view.host, "spam"));
  await click(button(view.host, "ham"));
  await type(view.host.querySelector<HTMLInputElement>('input[type="text"]')!, "typed");
  view.unmount();
  release();
  await settle();
  assert.deepEqual(api.writes, [
    [{ id: 1, rev: "r1", values: { label: "spam" } }],
    [{ id: 1, rev: "r1+", values: { label: "ham", label_reason: "typed" } }],
  ]);
});

void it("the table page follows the current row after a page turn by hand", async () => {
  const many: Row[] = Array.from({ length: 4 }, (_, i) => ({ id: i + 1, rev: `r${i + 1}`, values: { text: `row ${i + 1}`, label: null } }));
  const table = JSON.stringify({
    version: 1,
    children: [{ type: "data_table", page_size: 2 }, { type: "row_viewer" }, { type: "label_controls", controls: [{ column: "label", control: "single", options: ["spam", "ham"] }] }],
  });
  const view = await mount(fakeApi(many), table);
  const page = (n: number) => formatMsg("artifacts.kit.table.page", { n, total: 2 });
  assert.ok(text(view.host).includes(page(1)));
  await click(view.host.querySelector<HTMLElement>(`button[aria-label="${msg("artifacts.kit.table.next_page")}"]`)!);
  assert.ok(text(view.host).includes(page(2)));
  await press(view.host, "j");
  assert.equal(shownRow(view.host), "row 2");
  assert.ok(text(view.host).includes(page(1)), "the table turns back to the current row");
  view.unmount();
});

void it("a filter bar with no controls shows no label filter", async () => {
  const view = await mount(fakeApi(ROWS), JSON.stringify({ version: 1, children: [{ type: "filter_bar" }, { type: "row_viewer" }] }));
  assert.ok(view.host.querySelector('input[type="search"]'));
  assert.ok(!view.host.querySelector('input[type="checkbox"]'), "no label filter");
  view.unmount();
});

void it("the progress bar shows 100% only when every row has a label", async () => {
  const rows: Row[] = Array.from({ length: 200 }, (_, i) => ({ id: i + 1, rev: `r${i + 1}`, values: { text: `t${i}`, label: i ? "spam" : null } }));
  const view = await mount(fakeApi(rows));
  const fill = view.host.querySelector<HTMLElement>('[role="progressbar"] > div')!;
  assert.equal(fill.style.width, "99%");
  view.unmount();
});


const CONFLICT = (label: string) => ({
  status: 409,
  code: "artifacts.bridge.conflict",
  params: { row_id: 1, rev: "r9", current: { text: "first row", label } },
});

void it("the bulk retry leaves out a conflict, and the conflict row shows the other value until the user chooses", async () => {
  setClientLocale("en");
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.rows[0]!.rev = "r9";
  api.rows[0]!.values.label = "ham";
  api.writeError = CONFLICT("ham");
  await click(button(view.host, "spam"));
  // The row shows the other writer's value and the conflict, not the unsaved value.
  assert.equal(button(view.host, "ham").getAttribute("aria-pressed"), "true");
  assert.equal(button(view.host, "spam").getAttribute("aria-pressed"), "false");
  assert.ok(text(view.host).includes(msg("artifacts.kit.save.conflict")));
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.save.conflict_mine", { value: "spam" })));
  await press(view.host, "j");
  api.writeError = { status: 500, code: "x" };
  await click(button(view.host, "spam"));
  await press(view.host, "j");
  const writes = api.writes.length;
  await click(button(view.host, msg("artifacts.retry")));
  assert.deepEqual(api.writes.slice(writes), [[{ id: 2, rev: "r2", values: { label: "spam" } }]], "only the failed row retries");
  assert.equal(api.rows[0]!.values.label, "ham", "the other change stays");
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.save.conflict_rows", { n: 1 })));
  await click(button(view.host, msg("artifacts.kit.open_row")));
  assert.equal(shownRow(view.host), "first row");
  await click(button(view.host, msg("artifacts.kit.save.keep_theirs")));
  assert.equal(api.writes.length, writes + 1, "keeping the other value writes nothing");
  assert.ok(!text(view.host).includes(msg("artifacts.kit.save.conflict")));
  assert.equal(button(view.host, "ham").getAttribute("aria-pressed"), "true");
  view.unmount();
  setClientLocale("he");
});

void it("keep my value writes over the other change only on the user's choice", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.rows[0]!.rev = "r9";
  api.rows[0]!.values.label = "ham";
  api.writeError = CONFLICT("ham");
  await click(button(view.host, "spam"));
  await click(button(view.host, msg("artifacts.kit.save.keep_mine")));
  assert.deepEqual(api.writes.at(-1), [{ id: 1, rev: "r9", values: { label: "spam" } }]);
  assert.equal(button(view.host, "spam").getAttribute("aria-pressed"), "true");
  view.unmount();
});

void it("an edit of another column on a conflict row saves alone and the conflict waits for a choice", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api, NUMBER_VIEW);
  api.rows[0]!.rev = "r9";
  api.rows[0]!.values.label = "ham";
  api.writeError = CONFLICT("ham");
  await click(button(view.host, "spam"));
  await type(numberInput(view.host), "0.5");
  await blur(numberInput(view.host));
  assert.deepEqual(api.writes.at(-1), [{ id: 1, rev: "r9", values: { score: 0.5 } }], "the unseen value does not go out");
  assert.equal(api.rows[0]!.values.label, "ham");
  assert.ok(text(view.host).includes(msg("artifacts.kit.save.conflict")), "the user still chooses");
  await click(button(view.host, msg("artifacts.kit.save.keep_mine")));
  assert.deepEqual(api.writes.at(-1)?.[0]?.values, { label: "spam" });
  assert.equal(api.rows[0]!.values.label, "spam");
  view.unmount();
});

void it("a new choice in the conflict column is the user's choice", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.rows[0]!.rev = "r9";
  api.rows[0]!.values.label = "ham";
  api.writeError = CONFLICT("ham");
  await click(button(view.host, "spam"));
  await click(button(view.host, "spam"));
  assert.equal(api.rows[0]!.values.label, "spam");
  assert.ok(!text(view.host).includes(msg("artifacts.kit.save.conflict")));
  view.unmount();
});

void it("a failed save still shows after the view closes and opens again", async () => {
  const api = fakeApi(ROWS);
  let view = await mount(api);
  api.writeError = { status: 500, code: "x" };
  await click(button(view.host, "spam"));
  view.unmount();
  view = await mount(api);
  assert.ok(text(view.host).includes(msg("artifacts.kit.save.failed")));
  assert.equal(button(view.host, "spam").getAttribute("aria-pressed"), "true", "the value stays for the retry");
  await click(button(view.host, msg("artifacts.retry")));
  assert.equal(api.rows[0]!.values.label, "spam");
  view.unmount();
});

void it("a save that fails after the view closed shows when it opens again", async () => {
  const api = fakeApi(ROWS);
  let view = await mount(api);
  let fail!: () => void;
  const gate = new Promise<void>((resolve) => (fail = resolve));
  const write = api.writeColumns;
  api.writeColumns = async (id, writes) => {
    api.writes.push(writes);
    await gate;
    throw { status: 500, code: "x" };
  };
  await click(button(view.host, "spam"));
  view.unmount();
  fail();
  await settle();
  api.writeColumns = write;
  view = await mount(api);
  assert.ok(text(view.host).includes(msg("artifacts.kit.save.failed")));
  view.unmount();
});

void it("the move buttons keep focus at the first and the last row, so the keys still work", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  const prev = button(view.host, msg("artifacts.kit.previous"));
  assert.equal(prev.hasAttribute("disabled"), false);
  assert.equal(prev.getAttribute("aria-disabled"), "true");
  await press(view.host, "j");
  await press(view.host, "j");
  const next = button(view.host, msg("artifacts.kit.next"));
  assert.equal(next.hasAttribute("disabled"), false, "a disabled button drops the focus");
  assert.equal(next.getAttribute("aria-disabled"), "true");
  await click(next);
  assert.equal(shownRow(view.host), HEBREW_ROW);
  await press(view.host, "k", next);
  assert.equal(shownRow(view.host), "second row");
  view.unmount();
});

void it("a multi control adds to a saved single value, and yes or no shows a saved 'yes'", async () => {
  const content = JSON.stringify({
    version: 1,
    label_column: "tags",
    children: [
      { type: "row_viewer" },
      {
        type: "label_controls",
        controls: [
          { column: "tags", control: "multi", options: ["spam", "ham"] },
          { column: "ok", control: "yes_no" },
        ],
      },
    ],
  });
  const api = fakeApi([
    { id: 1, rev: "r1", values: { text: "a", tags: "spam", ok: "yes" } },
    { id: 2, rev: "r2", values: { text: "b", tags: '["ham"]', ok: "false" } },
  ]);
  const view = await mount(api, content);
  assert.equal(button(view.host, "spam").getAttribute("aria-pressed"), "true");
  assert.equal(button(view.host, msg("artifacts.kit.yes")).getAttribute("aria-pressed"), "true");
  await click(button(view.host, "ham"));
  assert.deepEqual(api.writes[0], [{ id: 1, rev: "r1", values: { tags: ["spam", "ham"] } }]);
  await press(view.host, "j");
  assert.equal(button(view.host, "ham").getAttribute("aria-pressed"), "true");
  assert.equal(button(view.host, msg("artifacts.kit.no")).getAttribute("aria-pressed"), "true");
  await press(view.host, "1");
  assert.deepEqual(api.writes[1], [{ id: 2, rev: "r2", values: { tags: ["ham", "spam"] } }]);
  view.unmount();
});

const BIG_CONTROLS = Array.from({ length: 10 }, (_, i) => ({
  column: `c${i}`,
  control: "multi" as const,
  options: Array.from({ length: 50 }, (_, j) => `${i}-${j}-${"o".repeat(240)}`),
}));

void it("AI help says when the label choices are too long for the model, and makes no call", async () => {
  const api = fakeApi(ROWS);
  const content = JSON.stringify({
    version: 1,
    label_column: "c0",
    children: [{ type: "row_viewer" }, { type: "label_controls", controls: BIG_CONTROLS }, { type: "ai_help", model: "m1" }],
  });
  const view = await mount(api, content);
  await click(button(view.host, msg("artifacts.kit.ai.suggest")));
  assert.equal(api.calls.length, 0);
  assert.ok(text(view.host).includes(msg("artifacts.kit.model.too_large")));
  view.unmount();
});

void it("every prompt that goes out stays under the bridge's limit", () => {
  const values = Object.fromEntries(Array.from({ length: 100 }, (_, i) => [`v${i}`, "x".repeat(5_000)]));
  const row = { id: 1, rev: "r", values };
  const prompt = suggestionPrompt(row, BIG_CONTROLS.slice(0, 5), "g".repeat(20_000));
  assert.ok(prompt !== null && prompt.length < 100_000, `prompt length ${prompt?.length}`);
  assert.equal(suggestionPrompt(row, BIG_CONTROLS, "g".repeat(20_000)), null);
});

void it("the judge prompt follows a new saved prompt, but keeps the user's unsaved text", async () => {
  const api = fakeApi(ROWS);
  const viewWith = (prompt: string) =>
    JSON.stringify({ ...JSON.parse(VIEW), children: [...JSON.parse(VIEW).children.slice(0, 4), { type: "judge", model: "m1", prompt }] });
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const render = async (content: string) => {
    await act(async () => {
      root.render(<ComponentView content={content} title="Labels" artifactId="a1" onError={() => {}} api={api} />);
    });
    await settle();
  };
  await render(viewWith("first prompt"));
  const area = () => host.querySelector<HTMLTextAreaElement>("textarea")!;
  assert.equal(area().value, "first prompt");
  await render(viewWith("second prompt"));
  assert.equal(area().value, "second prompt");
  const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, "value")!.set!;
  await act(async () => {
    setter.call(area(), "my draft");
    area().dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await render(viewWith("third prompt"));
  assert.equal(area().value, "my draft");
  act(() => root.unmount());
  host.remove();
});

void it("the table and the row viewer give the same row the same number", async () => {
  const content = JSON.stringify({
    version: 1,
    label_column: "label",
    children: [
      { type: "filter_bar" },
      { type: "data_table", columns: ["label"] },
      { type: "row_viewer" },
      { type: "label_controls", controls: [{ column: "label", control: "single", options: ["spam", "ham"] }] },
    ],
  });
  const view = await mount(fakeApi(ROWS), content);
  await type(view.host.querySelector<HTMLInputElement>('input[type="search"]')!, "second");
  await settle();
  const tableText = view.host.querySelector("tbody button")!.textContent;
  const viewer = [...view.host.querySelectorAll("section")].find((s) => s.querySelector("dl"))!;
  assert.equal(viewer.getAttribute("aria-label"), tableText);
  view.unmount();
});

void it("typed text that is not valid survives closing the view, and text on a row the filter left saves", async () => {
  const api = fakeApi(ROWS);
  let view = await mount(api, NUMBER_VIEW);
  await type(numberInput(view.host), "0.5");
  await type(view.host.querySelector<HTMLInputElement>('input[type="search"]')!, "second");
  await settle();
  await type(numberInput(view.host), "7");
  view.unmount();
  await settle();
  assert.deepEqual(api.writes, [[{ id: 1, rev: "r1", values: { score: 0.5 } }]], "the valid text on the row the filter left saves");
  view = await mount(api, NUMBER_VIEW);
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.draft_rows", { n: 1 })));
  await click(button(view.host, msg("artifacts.kit.open_row")));
  assert.equal(shownRow(view.host), "second row");
  assert.equal(numberInput(view.host).value, "7");
  assert.equal(numberInput(view.host).getAttribute("aria-invalid"), "true");
  view.unmount();
});

void it("the progress line gives the current row the same number as the row viewer, also under a filter", async () => {
  setClientLocale("en");
  const view = await mount(fakeApi(ROWS));
  await type(view.host.querySelector<HTMLInputElement>('input[type="search"]')!, "second");
  await settle();
  const viewer = [...view.host.querySelectorAll("section")].find((s) => s.querySelector("dl"))!;
  // The fake rows' ids start at 1; the number is the id plus one, as for the bridge's ids from 0.
  assert.equal(viewer.getAttribute("aria-label"), formatMsg("artifacts.kit.row.title", { n: 3 }));
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.progress.position", { n: 3, total: 3 })));
  view.unmount();
  setClientLocale("he");
});

void it("a conflict on more than one column names each column of the user's value", async () => {
  setClientLocale("en");
  const api = fakeApi(ROWS);
  const view = await mount(api, NUMBER_VIEW);
  api.writeError = { status: 500, code: "x" };
  await click(button(view.host, "spam"));
  api.rows[0]!.rev = "r9";
  api.writeError = CONFLICT("ham");
  await type(numberInput(view.host), "0.5");
  await blur(numberInput(view.host));
  assert.deepEqual(api.writes.at(-1), [{ id: 1, rev: "r1", values: { label: "spam", score: 0.5 } }]);
  assert.ok(
    text(view.host).includes(formatMsg("artifacts.kit.save.conflict_mine", { value: "label: spam; score: 0.5" })),
    text(view.host),
  );
  view.unmount();
  setClientLocale("he");
});

void it("the row counts read right for one row", () => {
  for (const key of [
    "artifacts.kit.save.failed_rows",
    "artifacts.kit.save.conflict_rows",
    "artifacts.kit.draft_rows",
    "artifacts.kit.judge.test",
    "artifacts.kit.save.gone_rows",
  ] as const) {
    for (const locale of ["en", "he"] as const) {
      setClientLocale(locale);
      assert.notEqual(formatMsg(key, { n: 1 }), formatMsg(key, { n: 2 }).replace("2", "1"), `${locale} ${key}`);
    }
  }
  setClientLocale("he");
});

void it("Open on a notice keeps the filter when typed text that is not valid keeps the user on the row", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api, NUMBER_VIEW);
  const search = () => view.host.querySelector<HTMLInputElement>('input[type="search"]')!;
  await type(numberInput(view.host), "7");
  await type(search(), "second");
  await settle();
  await type(numberInput(view.host), "8");
  await click(button(view.host, msg("artifacts.kit.open_row")));
  assert.equal(shownRow(view.host), "second row");
  assert.equal(search().value, "second", "the filter stays while the user stays");
  view.unmount();
});

void it("a save on a row that is gone shows on another row, and the next read drops it", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.writeError = { status: 409, code: "artifacts.bridge.conflict", params: { row_id: 1 } };
  await click(button(view.host, "spam"));
  assert.ok(text(view.host).includes(msg("artifacts.kit.save.gone")));
  await press(view.host, "j");
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.save.gone_rows", { n: 1 })));
  api.rows.splice(0, 1);
  await act(async () => {
    window.dispatchEvent(new dom.window.Event("focus"));
  });
  await settle();
  assert.ok(!text(view.host).includes(formatMsg("artifacts.kit.save.gone_rows", { n: 1 })));
  view.unmount();
});

void it("typed text on a row that is gone shows no notice", async () => {
  const api = fakeApi(ROWS);
  let view = await mount(api, NUMBER_VIEW);
  await type(view.host.querySelector<HTMLInputElement>('input[type="search"]')!, "second");
  await settle();
  await type(numberInput(view.host), "7");
  view.unmount();
  await settle();
  api.rows.splice(1, 1);
  view = await mount(api, NUMBER_VIEW);
  assert.ok(!text(view.host).includes(formatMsg("artifacts.kit.draft_rows", { n: 1 })));
  view.unmount();
});

void it("the table's last-page button keeps the focus in the view", async () => {
  const many: Row[] = Array.from({ length: 4 }, (_, i) => ({ id: i + 1, rev: `r${i + 1}`, values: { text: `row ${i + 1}`, label: null } }));
  const table = JSON.stringify({ version: 1, children: [{ type: "data_table", page_size: 2 }, { type: "row_viewer" }] });
  const view = await mount(fakeApi(many), table);
  const next = () => view.host.querySelector<HTMLButtonElement>(`button[aria-label="${msg("artifacts.kit.table.next_page")}"]`)!;
  await click(next());
  assert.equal(next().disabled, false);
  assert.equal(next().getAttribute("aria-disabled"), "true");
  await click(next());
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.table.page", { n: 2, total: 2 })));
  view.unmount();
});

void it("a table cell keeps the table's alignment and gives its value its own direction", async () => {
  const view = await mount(fakeApi(ROWS), JSON.stringify({ version: 1, children: [{ type: "data_table", page_size: 5 }] }));
  const cells = [...view.host.querySelectorAll("th, td")];
  assert.ok(cells.length > 0);
  for (const cell of cells) assert.equal(cell.getAttribute("dir"), null);
  assert.ok(view.host.querySelector('td [dir="auto"]'));
  view.unmount();
});

void it("a number that is not valid names its reason to a screen reader", async () => {
  const view = await mount(fakeApi(ROWS), NUMBER_VIEW);
  await type(numberInput(view.host), "7");
  const id = numberInput(view.host).getAttribute("aria-describedby");
  assert.ok(id);
  assert.ok(view.host.querySelector(`[id="${id}"]`)?.textContent);
  view.unmount();
});

void it("each Open button names its notice", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.rows[0]!.rev = "r9";
  api.rows[0]!.values.label = "ham";
  api.writeError = CONFLICT("ham");
  await click(button(view.host, "spam"));
  await press(view.host, "j");
  const open = button(view.host, msg("artifacts.kit.open_row"));
  const id = open.getAttribute("aria-describedby");
  assert.ok(id);
  assert.ok(view.host.querySelector(`[id="${id}"]`)?.textContent?.includes(formatMsg("artifacts.kit.save.conflict_rows", { n: 1 })));
  view.unmount();
});

void it("the current row that is gone has a way to drop its value", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.writeError = { status: 409, code: "artifacts.bridge.conflict", params: { row_id: 1 } };
  await click(button(view.host, "spam"));
  assert.ok(text(view.host).includes(msg("artifacts.kit.save.gone")));
  await click(button(view.host, msg("shared.dismiss")));
  assert.ok(!text(view.host).includes(msg("artifacts.kit.save.gone")));
  assert.equal(button(view.host, "spam").getAttribute("aria-pressed"), "false");
  view.unmount();
});

void it("the counts read right for one row in English", () => {
  setClientLocale("en");
  assert.ok(!formatMsg("artifacts.kit.progress.count", { done: 1, total: 1 }).includes("rows"));
  assert.ok(!formatMsg("artifacts.kit.judge.running", { done: 1, total: 1 }).includes("rows"));
  setClientLocale("he");
});

void it("a conflict on a row that leaves the dataset goes away on the next read", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.rows[0]!.rev = "r9";
  api.rows[0]!.values.label = "ham";
  api.writeError = CONFLICT("ham");
  await click(button(view.host, "spam"));
  await press(view.host, "j");
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.save.conflict_rows", { n: 1 })));
  api.rows.splice(0, 1);
  await act(async () => {
    window.dispatchEvent(new dom.window.Event("focus"));
  });
  await settle();
  assert.ok(!text(view.host).includes(formatMsg("artifacts.kit.save.conflict_rows", { n: 1 })));
  view.unmount();
});

void it("Dismiss on a gone save drops the waiting conflict values too", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api, NUMBER_VIEW);
  api.rows[0]!.rev = "r9";
  api.rows[0]!.values.label = "ham";
  api.writeError = CONFLICT("ham");
  await click(button(view.host, "spam"));
  api.writeError = { status: 409, code: "artifacts.bridge.conflict", params: { row_id: 1 } };
  await type(numberInput(view.host), "0.5");
  await blur(numberInput(view.host));
  assert.ok(text(view.host).includes(msg("artifacts.kit.save.gone")));
  await click(button(view.host, msg("shared.dismiss")));
  assert.ok(!text(view.host).includes(msg("artifacts.kit.save.conflict")));
  view.unmount();
});

void it("Keep the other value on a second conflict brings back the waiting conflict", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api, NUMBER_VIEW);
  api.rows[0]!.rev = "r9";
  api.rows[0]!.values.label = "ham";
  api.writeError = CONFLICT("ham");
  await click(button(view.host, "spam"));
  api.writeError = CONFLICT("ham");
  await type(numberInput(view.host), "0.5");
  await blur(numberInput(view.host));
  await click(button(view.host, msg("artifacts.kit.save.keep_theirs")));
  assert.ok(text(view.host).includes(msg("artifacts.kit.save.conflict")));
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.save.conflict_mine", { value: "spam" })));
  view.unmount();
});

void it("the Retry and Dismiss buttons in the notices name their notice", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.writeError = { status: 500, code: "x" };
  await click(button(view.host, "spam"));
  await press(view.host, "j");
  const retry = button(view.host, msg("artifacts.retry"));
  const id = retry.getAttribute("aria-describedby");
  assert.ok(id && view.host.querySelector(`[id="${id}"]`)?.textContent?.includes(formatMsg("artifacts.kit.save.failed_rows", { n: 1 })));
  view.unmount();
});

void it("a new choice in a waiting conflict column drops that waiting value", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api, NUMBER_VIEW);
  api.rows[0]!.rev = "r9";
  api.rows[0]!.values.label = "ham";
  api.writeError = CONFLICT("ham");
  await click(button(view.host, "spam"));
  api.writeError = CONFLICT("ham");
  await type(numberInput(view.host), "0.5");
  await blur(numberInput(view.host));
  await click(button(view.host, "ham"));
  assert.deepEqual(api.writes.at(-1)?.[0]?.values, { label: null });
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.save.conflict_mine", { value: "0.5" })), "only the score waits");
  view.unmount();
});

void it("closing the view does not save typed text on a row that left the dataset", async () => {
  const api = fakeApi(ROWS);
  let view = await mount(api, NUMBER_VIEW);
  await type(numberInput(view.host), "0.5");
  await type(view.host.querySelector<HTMLInputElement>('input[type="search"]')!, "second");
  await settle();
  api.rows.splice(0, 1);
  await act(async () => {
    window.dispatchEvent(new dom.window.Event("focus"));
  });
  await settle();
  view.unmount();
  await settle();
  api.dataRead = () => new Promise(() => {});
  view = await mount(api, NUMBER_VIEW);
  assert.ok(!text(view.host).includes(formatMsg("artifacts.kit.save.gone_rows", { n: 1 })));
  view.unmount();
});

void it("typed text saves with the revision the user saw, so a shifted row gives a conflict", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api, NUMBER_VIEW);
  await type(numberInput(view.host), "0.5");
  // Another row moves into this position while the user types.
  api.rows[0]!.values.text = "other row";
  api.rows[0]!.rev = "rX";
  await act(async () => {
    window.dispatchEvent(new dom.window.Event("focus"));
  });
  await settle();
  api.writeError = { status: 409, code: "artifacts.bridge.conflict", params: { row_id: 1, rev: "rX", current: { text: "other row", label: null } } };
  await blur(numberInput(view.host));
  assert.equal(api.writes.at(-1)?.[0]?.rev, "r1");
  assert.ok(text(view.host).includes(msg("artifacts.kit.save.conflict")));
  view.unmount();
});

void it("the Suggest button stays in the focus order while it asks, and asks once", async () => {
  const api = fakeApi(ROWS);
  api.modelAnswer = () => new Promise(() => {});
  const view = await mount(api);
  const suggest = button(view.host, msg("artifacts.kit.ai.suggest"));
  await click(suggest);
  assert.equal(suggest.hasAttribute("disabled"), false);
  assert.equal(suggest.getAttribute("aria-disabled"), "true");
  await click(suggest);
  assert.equal(api.calls.length, 1);
  view.unmount();
});

void it("the judge test button and prompt keep the focus while the test runs", async () => {
  const api = fakeApi([
    { id: 1, rev: "r1", values: { text: "a", label: "spam" } },
    { id: 2, rev: "r2", values: { text: "b", label: "ham" } },
  ]);
  api.modelAnswer = () => new Promise(() => {});
  const view = await mount(api);
  const test = button(view.host, formatMsg("artifacts.kit.judge.test", { n: 2 }));
  await click(test);
  const area = view.host.querySelector("textarea")!;
  assert.equal(test.hasAttribute("disabled"), false);
  assert.equal(test.getAttribute("aria-disabled"), "true");
  assert.equal(area.hasAttribute("disabled"), false);
  assert.equal(area.readOnly, true);
  await click(test);
  assert.equal(api.calls.length, 1);
  view.unmount();
});

void it("a number with only a lower or an upper limit names that limit", async () => {
  const content = (limit: Record<string, number>) =>
    JSON.stringify({
      version: 1,
      label_column: "score",
      children: [{ type: "row_viewer" }, { type: "label_controls", controls: [{ column: "score", control: "number", ...limit }] }],
    });
  let view = await mount(fakeApi(ROWS), content({ min: 0 }));
  await type(numberInput(view.host), "-1");
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.number_min", { min: 0 })));
  view.unmount();
  view = await mount(fakeApi(ROWS), content({ max: 1 }));
  await type(numberInput(view.host), "2");
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.number_max", { max: 1 })));
  view.unmount();
});

void it("the row's save buttons name the save error", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.rows[0]!.rev = "r9";
  api.writeError = CONFLICT("ham");
  await click(button(view.host, "spam"));
  for (const label of [msg("artifacts.kit.save.keep_mine"), msg("artifacts.kit.save.keep_theirs")]) {
    const ids = button(view.host, label).getAttribute("aria-describedby")?.split(" ") ?? [];
    const named = ids.map((id) => view.host.querySelector(`[id="${id}"]`)?.textContent ?? "").join(" ");
    assert.ok(named.includes(msg("artifacts.kit.save.conflict")), label);
    assert.ok(named.includes(formatMsg("artifacts.kit.save.conflict_mine", { value: "spam" })), label);
  }
  api.writeError = { status: 500, code: "x" };
  await click(button(view.host, msg("artifacts.kit.save.keep_mine")));
  const id = button(view.host, msg("artifacts.retry")).getAttribute("aria-describedby");
  assert.ok(id && view.host.querySelector(`[id="${id}"]`)?.textContent?.includes(msg("artifacts.kit.save.failed")));
  view.unmount();
});

void it("a conflict row takes a newer change from a read, and Keep mine writes over that one", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.rows[0]!.rev = "r9";
  api.rows[0]!.values.label = "ham";
  api.writeError = CONFLICT("ham");
  await click(button(view.host, "spam"));
  api.rows[0]!.rev = "r10";
  api.rows[0]!.values.text = "edited again";
  await act(async () => {
    window.dispatchEvent(new dom.window.Event("focus"));
  });
  await settle();
  assert.equal(shownRow(view.host), "edited again");
  await click(button(view.host, msg("artifacts.kit.save.keep_mine")));
  assert.equal(api.writes.at(-1)?.[0]?.rev, "r10");
  assert.equal(api.rows[0]!.values.label, "spam");
  view.unmount();
});

void it("text typed while a save of the row is out keeps the revision the user saw after a conflict", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  const write = api.writeColumns;
  let release!: () => void;
  const gate = new Promise<void>((resolve) => (release = resolve));
  let first = true;
  const shifted = { status: 409, code: "artifacts.bridge.conflict", params: { row_id: 1, rev: "rB", current: { text: "other row", label: null } } };
  api.writeColumns = async (id, writes) => {
    if (!first) return write(id, writes);
    first = false;
    api.writes.push(writes);
    await gate;
    api.rows[0]!.rev = "rB";
    api.rows[0]!.values.text = "other row";
    throw shifted;
  };
  await click(button(view.host, "spam"));
  const reason = view.host.querySelector<HTMLInputElement>('input[type="text"]')!;
  await type(reason, "typed on the old record");
  release();
  await settle();
  api.writeError = shifted;
  await blur(reason);
  assert.equal(api.writes.at(-1)?.[0]?.rev, "r1");
  view.unmount();
});

void it("a choice keeps the revision the user saw for the row's other typed text", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api, NUMBER_VIEW);
  await type(numberInput(view.host), "1.5");
  await click(button(view.host, "spam"));
  api.rows[0]!.rev = "rZ";
  api.rows[0]!.values.text = "other row";
  await act(async () => {
    window.dispatchEvent(new dom.window.Event("focus"));
  });
  await settle();
  await type(numberInput(view.host), "0.5");
  api.writeError = { status: 409, code: "artifacts.bridge.conflict", params: { row_id: 1, rev: "rZ", current: { text: "other row", label: null } } };
  await blur(numberInput(view.host));
  assert.equal(api.writes.at(-1)?.[0]?.rev, "r1+");
  view.unmount();
});

void it("Keep mine after a conflict writes with the latest revision, also with a second save queued", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  await type(view.host.querySelector<HTMLInputElement>('input[type="text"]')!, "a reason");
  api.rows[0]!.rev = "r9";
  api.rows[0]!.values.label = "agent";
  const write = api.writeColumns;
  let release!: () => void;
  const gate = new Promise<void>((resolve) => (release = resolve));
  let first = true;
  api.writeColumns = async (id, writes) => {
    if (!first) return write(id, writes);
    first = false;
    api.writes.push(writes);
    await gate;
    throw CONFLICT("agent");
  };
  await click(button(view.host, "spam"));
  await press(view.host, "2");
  release();
  await settle();
  await click(button(view.host, msg("artifacts.kit.save.keep_mine")));
  assert.equal(api.writes.at(-1)?.[0]?.rev, "r9");
  assert.equal(api.rows[0]!.values.label, "ham");
  assert.ok(!text(view.host).includes(msg("artifacts.kit.save.conflict")));
  view.unmount();
});

void it("a Retry after a failed save still sends the revision the user saw", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api, NUMBER_VIEW);
  await type(numberInput(view.host), "0.5");
  api.rows[0]!.values.text = "other row";
  api.rows[0]!.rev = "rX";
  await act(async () => {
    window.dispatchEvent(new dom.window.Event("focus"));
  });
  await settle();
  api.writeError = { status: 500, code: "x" };
  await blur(numberInput(view.host));
  assert.equal(api.writes.at(-1)?.[0]?.rev, "r1");
  api.writeError = { status: 409, code: "artifacts.bridge.conflict", params: { row_id: 1, rev: "rX", current: { text: "other row", label: null } } };
  await click(button(view.host, msg("artifacts.retry")));
  assert.equal(api.writes.at(-1)?.[0]?.rev, "r1");
  assert.equal(api.rows[0]!.values.score, undefined);
  view.unmount();
});

void it("after Keep mine, the next save on a row with typed text writes with no new conflict", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  await type(view.host.querySelector<HTMLInputElement>('input[type="text"]')!, "a reason");
  api.rows[0]!.rev = "r9";
  api.rows[0]!.values.label = "agent";
  api.writeError = CONFLICT("agent");
  await click(button(view.host, "spam"));
  await click(button(view.host, msg("artifacts.kit.save.keep_mine")));
  assert.equal(api.rows[0]!.values.label, "spam");
  await click(button(view.host, "ham"));
  assert.equal(api.writes.at(-1)?.[0]?.rev, "r9+");
  assert.equal(api.rows[0]!.values.label, "ham");
  assert.ok(!text(view.host).includes(msg("artifacts.kit.save.conflict")));
  view.unmount();
});

void it("after Keep the other value, the next save on a row with typed text writes with no new conflict", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  await type(view.host.querySelector<HTMLInputElement>('input[type="text"]')!, "a reason");
  api.rows[0]!.rev = "r9";
  api.rows[0]!.values.label = "agent";
  api.writeError = CONFLICT("agent");
  await click(button(view.host, "spam"));
  await click(button(view.host, msg("artifacts.kit.save.keep_theirs")));
  await click(button(view.host, "ham"));
  assert.equal(api.writes.at(-1)?.[0]?.rev, "r9");
  assert.equal(api.rows[0]!.values.label, "ham");
  view.unmount();
});

void it("a row button that goes away after its click gives the focus back to the view", async () => {
  const api = fakeApi(ROWS);
  api.modelAnswer = () => Promise.resolve({ text: 'Answer: {"label": "spam"}', spent_cents: 1, cap_cents: 50 });
  const view = await mount(api);
  const region = view.host.querySelector('[role="region"]')!;
  const clickFocused = async (label: string) => {
    const el = button(view.host, label);
    el.focus();
    await click(el);
    assert.ok(region.contains(document.activeElement), `${label}: the focus stays in the view`);
  };
  for (const label of [msg("artifacts.kit.ai.accept"), msg("shared.dismiss")]) {
    await click(button(view.host, msg("artifacts.kit.ai.suggest")));
    await clickFocused(label);
  }
  api.rows[0]!.rev = "r9";
  api.writeError = CONFLICT("ham");
  await click(button(view.host, "ham"));
  await clickFocused(msg("artifacts.kit.save.keep_theirs"));
  api.writeError = CONFLICT("spam");
  api.rows[0]!.rev = "r8";
  await click(button(view.host, "spam"));
  api.writeError = { status: 500, code: "x" };
  await clickFocused(msg("artifacts.kit.save.keep_mine"));
  await clickFocused(msg("artifacts.retry"));
  api.writeError = { status: 409, code: "artifacts.bridge.conflict", params: { row_id: 1 } };
  await click(button(view.host, "ham"));
  await clickFocused(msg("shared.dismiss"));
  view.unmount();
});

void it("the Cantonese kit strings use one word for a row", () => {
  const catalog = buildActiveCatalog("yue") as Record<string, string>;
  const kit = Object.entries(catalog).filter(([key]) => key.startsWith("artifacts.kit."));
  assert.ok(kit.length > 0);
  for (const [key, value] of kit) assert.ok(!value.includes("行"), key);
  assert.equal(catalog["artifacts.kit.judge.test"]?.split("列").length, 2, "judge.test says 列 once");
});

void it("the progress counts every row of the dataset, also the rows the view did not load", async () => {
  const api = fakeApi(ROWS.map((r) => ({ ...r, values: { ...r.values, label: "spam" } })));
  const read = api.dataRead;
  // The view loads only the first rows of a large dataset.
  api.dataRead = async (id, params) => ({ ...(await read(id, params)), total: 8000 });
  const view = await mount(api);
  assert.ok(text(view.host).includes(formatMsg("artifacts.kit.progress.count", { done: 3, total: 8000 })));
  assert.ok(!text(view.host).includes(msg("artifacts.kit.progress.all_done")));
  assert.equal(view.host.querySelector('[role="progressbar"]')?.getAttribute("aria-valuemax"), "8000");
  view.unmount();
});

void it("AI help's Dismiss is the same word as the kit's other Dismiss", async () => {
  const api = fakeApi(ROWS);
  api.modelAnswer = () => Promise.resolve({ text: 'Answer: {"label": "spam"}', spent_cents: 1, cap_cents: 50 });
  const view = await mount(api);
  await click(button(view.host, msg("artifacts.kit.ai.suggest")));
  const section = view.host.querySelector(`section[aria-label="${msg("artifacts.kit.ai.title")}"]`) ?? view.host;
  assert.ok([...section.querySelectorAll("button")].some((b) => b.textContent === msg("shared.dismiss")));
  view.unmount();
});

void it("a notice or load button that goes away after its click gives the focus back to the view", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  const region = view.host.querySelector('[role="region"]')!;
  const clickFocused = async (label: string) => {
    const el = button(view.host, label);
    el.focus();
    await click(el);
    assert.ok(region.contains(document.activeElement), `${label}: the focus stays in the view`);
  };
  api.writeError = { status: 500, code: "x" };
  await click(button(view.host, "spam"));
  await press(view.host, "j");
  await clickFocused(msg("artifacts.retry"));
  await press(view.host, "k");
  api.rows[0]!.rev = "r9";
  api.writeError = CONFLICT("ham");
  await click(button(view.host, "ham"));
  await press(view.host, "j");
  await clickFocused(msg("artifacts.kit.open_row"));
  api.writeError = { status: 409, code: "artifacts.bridge.conflict", params: { row_id: 1 } };
  await click(button(view.host, "spam"));
  await press(view.host, "j");
  await clickFocused(msg("shared.dismiss"));
  view.unmount();

  const failing = fakeApi(ROWS);
  failing.readError = { status: 500, code: "x" };
  const again = await mount(failing);
  failing.readError = null;
  const retry = button(again.host, msg("artifacts.retry"));
  retry.focus();
  await click(retry);
  assert.ok(again.host.querySelector('[role="region"]')!.contains(document.activeElement), "load Retry: the focus stays in the view");
  again.unmount();
});

void it("the keep and failed-save strings do not use the word for save to mean keep", () => {
  // The Hebrew verb "to save", spelled by code points: the lint keeps Hebrew literals out of code.
  const SAVE_HE = String.fromCodePoint(0x05dc, 0x05e9, 0x05de, 0x05d5, 0x05e8);
  const he = buildActiveCatalog("he") as Record<string, string>;
  for (const key of ["artifacts.kit.save.keep_mine", "artifacts.kit.save.keep_theirs"]) assert.ok(!he[key]!.includes(SAVE_HE), key);
  const failed = (locale: "ru" | "ar" | "uk") => (buildActiveCatalog(locale) as Record<string, string>)["artifacts.kit.save.failed"]!;
  assert.equal(failed("ru").match(/сохран/gi)?.length, 1, "ru");
  assert.equal(failed("ar").match(/حفظ|محفوظ/g)?.length, 1, "ar");
  // A choice has no field, so the text does not say the value stays in one.
  for (const [locale, field] of [["ru", "пол"], ["ar", "الحقل"], ["uk", "пол"]] as const) assert.ok(!failed(locale).includes(field), locale);
});

void it("a number field takes a decimal comma only where the locale's decimal mark is a comma", async () => {
  const { parseDraft } = await import("./LabelControls");
  const c = { column: "score", control: "number", min: 0, max: 1 } as const;
  setClientLocale("de");
  assert.equal(parseDraft("0,8", c), 0.8);
  assert.equal(parseDraft(" -0,5 ", { column: "score", control: "number" }), -0.5);
  assert.equal(parseDraft("1,2,3", c), undefined);
  // In English a comma groups thousands, so "1,000" is not valid and does not save as 1.
  setClientLocale("en");
  assert.equal(parseDraft("1,000", { column: "score", control: "number" }), undefined);
  assert.equal(parseDraft("0,8", c), undefined);
  assert.equal(parseDraft("0.8", c), 0.8);
});

void it("the model prompt names a number control's single limit", () => {
  const row = { id: 1, rev: "r", values: { text: "t" } };
  const atLeast = suggestionPrompt(row, [{ column: "score", control: "number", min: 0 }])!;
  const atMost = suggestionPrompt(row, [{ column: "score", control: "number", max: 5 }])!;
  assert.match(atLeast, /a number of at least 0/);
  assert.match(atMost, /a number of at most 5/);
});

// SKY-1072: the dataset lock takes one writer at a time (NOWAIT), so a second write
// at the same time gets 409 artifacts.bridge.busy.
const BUSY = { status: 409, code: "artifacts.bridge.busy" };

/** Make the fake bridge reject a write that starts while another write runs. */
function oneWriterAtATime(api: ReturnType<typeof fakeApi>) {
  const write = api.writeColumns;
  const state = { active: 0, overlaps: 0, release: () => {} };
  let gate = new Promise<void>((resolve) => (state.release = resolve));
  api.writeColumns = async (id, writes) => {
    if (state.active > 0) {
      state.overlaps += 1;
      throw BUSY;
    }
    state.active += 1;
    try {
      await gate;
      return await write(id, writes);
    } finally {
      state.active -= 1;
    }
  };
  return {
    state,
    open: () => {
      state.release();
      gate = Promise.resolve();
    },
  };
}

void it("two quick labels on adjacent rows both save, one write at a time", async () => {
  const api = fakeApi(ROWS);
  const lock = oneWriterAtATime(api);
  const view = await mount(api);
  await press(view.host, "1");
  await press(view.host, "j");
  await press(view.host, "2");
  lock.open();
  await settle();
  assert.equal(lock.state.overlaps, 0, "a write never starts while another write runs");
  assert.equal(api.rows[0]!.values.label, "spam");
  assert.equal(api.rows[1]!.values.label, "ham");
  assert.ok(!text(view.host).includes(msg("artifacts.kit.save.failed")), "no save failed");
  assert.ok(!text(view.host).includes(formatMsg("artifacts.kit.save.failed_rows", { n: 1 })), "no save failed");
  view.unmount();
});

void it("a save that finds the dataset busy tries again and saves", async () => {
  const api = fakeApi(ROWS);
  const view = await mount(api);
  api.writeError = BUSY;
  await press(view.host, "1");
  for (let i = 0; i < 40 && api.rows[0]!.values.label !== "spam"; i++) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
  }
  assert.equal(api.writes.length, 2, "the busy write went out again");
  assert.equal(api.rows[0]!.values.label, "spam");
  view.unmount();
});

void it("a save that stays busy stops after three retries, and the next row still saves", async () => {
  const api = fakeApi(ROWS);
  const write = api.writeColumns;
  api.writeColumns = async (id, writes) => {
    if (writes.some((w) => w.id === 1)) {
      api.writes.push(writes);
      throw BUSY;
    }
    return write(id, writes);
  };
  // Run the retry waits at once, and keep them to check the back-off. The 5 second timer is the
  // save mark's own.
  const realSetTimeout = globalThis.setTimeout;
  const waits: number[] = [];
  globalThis.setTimeout = ((fn: () => void, ms?: number) => {
    if (ms && ms >= 250 && ms < 5000) {
      waits.push(ms);
      return realSetTimeout(fn, 0);
    }
    return realSetTimeout(fn, ms);
  }) as typeof setTimeout;
  try {
    const view = await mount(api);
    await press(view.host, "1");
    await press(view.host, "j");
    await press(view.host, "2");
    for (let i = 0; i < 20 && api.rows[1]!.values.label !== "ham"; i++) await settle();
    await settle();
    const firstRow = api.writes.filter((w) => w.some((r) => r.id === 1));
    assert.equal(firstRow.length, 4, "the first write and three retries, then no more");
    assert.deepEqual(waits, [250, 500, 1_000]);
    assert.equal(api.rows[0]!.values.label, null);
    assert.equal(api.rows[1]!.values.label, "ham", "the next row saves after the failed one");
    const banner = view.host.querySelector('[role="alert"]');
    assert.ok(banner?.textContent?.includes(formatMsg("artifacts.kit.save.failed_rows", { n: 1 })));
    await press(view.host, "k");
    assert.equal(shownRow(view.host), "first row");
    assert.ok(text(view.host).includes(msg("artifacts.kit.save.busy")), "the row says the dataset is busy");
    view.unmount();
  } finally {
    globalThis.setTimeout = realSetTimeout;
  }
});

void describe("the not-labeled filter and rows that have a label (SKY-1073)", () => {
  const unlabeledFilter = (host: HTMLElement) => [...host.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')][0]!;

  void it("turning the filter on moves off a row that already has a label", async () => {
    const api = fakeApi(ROWS);
    const view = await mount(api);
    await press(view.host, "1");
    assert.equal(shownRow(view.host), "first row");
    await click(unlabeledFilter(view.host));
    assert.equal(shownRow(view.host), "second row", "the view moves to the next row with no label");
    await press(view.host, "2");
    assert.equal(api.rows[0]!.values.label, "spam", "a number key does not overwrite the earlier label");
    assert.equal(api.rows[1]!.values.label, "ham");
    view.unmount();
  });

  void it("a row labeled under the filter stays only until the filter turns on again", async () => {
    const api = fakeApi(ROWS);
    const view = await mount(api);
    await click(unlabeledFilter(view.host));
    await press(view.host, "1");
    assert.equal(shownRow(view.host), "first row", "the row just labeled stays under the cursor");
    await click(unlabeledFilter(view.host));
    assert.equal(shownRow(view.host), "first row", "with the filter off, every row shows");
    await click(unlabeledFilter(view.host));
    assert.equal(shownRow(view.host), "second row", "the filter turned on again drops the labeled row");
    view.unmount();
  });

  void it("a row labeled in a text field stays under the cursor when the field loses focus", async () => {
    const content = JSON.stringify({
      version: 1,
      label_column: "label",
      children: [
        { type: "filter_bar" },
        { type: "row_viewer" },
        { type: "label_controls", controls: [{ column: "label", control: "text" }] },
      ],
    });
    const api = fakeApi(ROWS);
    const view = await mount(api, content);
    await click(unlabeledFilter(view.host));
    const field = view.host.querySelector<HTMLInputElement>('input[type="text"]')!;
    await type(field, "spam");
    await blur(field);
    assert.equal(api.rows[0]!.values.label, "spam");
    assert.equal(shownRow(view.host), "first row", "the row just labeled stays under the cursor");
    view.unmount();
  });
});

/** Replace the wait clock; `pass` moves it and lets the wait line tick. */
function waitClock() {
  let now = performance.now();
  let date = Date.now();
  mock.timers.enable({ apis: ["setInterval"] });
  mock.method(performance, "now", () => now);
  mock.method(Date, "now", () => date);
  return {
    pass: async (ms: number) => {
      now += ms;
      date += ms;
      await act(async () => mock.timers.tick(ms));
    },
    restore: () => {
      mock.timers.reset();
      mock.restoreAll();
    },
  };
}

void it("a long judge test shows how many rows it tested, once, and takes the line away at the end", async () => {
  const api = fakeApi([
    { id: 1, rev: "r1", values: { text: "a", label: "spam" } },
    { id: 2, rev: "r2", values: { text: "b", label: "ham" } },
  ]);
  let answer: (value: unknown) => void = () => {};
  api.modelAnswer = () =>
    api.calls.length === 1
      ? Promise.resolve({ text: '{"label": "spam"}', spent_cents: 1, cap_cents: 50 })
      : new Promise((resolve) => (answer = resolve));
  const view = await mount(api);
  const clock = waitClock();
  try {
    await click(button(view.host, formatMsg("artifacts.kit.judge.test", { n: 2 })));
    const label = formatMsg("artifacts.kit.judge.running", { done: 1, total: 2 });
    const bar = () => view.host.querySelector(`[role="progressbar"][aria-label="${label}"]`);
    assert.ok(!bar(), "a short test shows no line");
    await clock.pass(6000);
    assert.equal(bar()?.getAttribute("aria-valuenow"), "50", "the real share, not a guess");
    await act(async () => answer({ text: '{"label": "ham"}', spent_cents: 2, cap_cents: 50 }));
    assert.ok(!bar());
  } finally {
    clock.restore();
    view.unmount();
  }
});

void it("a long first read shows the rows it has, and a failed one shows only its error", async () => {
  const api = fakeApi(ROWS);
  const read = api.dataRead;
  let fail: (error: unknown) => void = () => {};
  api.dataRead = async (id, params) => {
    if (params.offset > 0) return new Promise((_resolve, reject) => (fail = reject));
    const page = await read(id, params);
    return { ...page, rows: page.rows.slice(0, 1), total: 4 };
  };
  const clock = waitClock();
  const view = await mount(api);
  try {
    await clock.pass(6000);
    const bar = () => view.host.querySelector('[role="progressbar"]');
    assert.equal(bar()?.getAttribute("aria-valuenow"), "25");
    await act(async () => fail({ status: 500, code: "internal" }));
    assert.ok(!bar());
    assert.ok(text(view.host).includes(msg("artifacts.kit.load_failed")));
  } finally {
    clock.restore();
    view.unmount();
  }
});

void it("a return to a row whose AI question still runs shows bones, then the progress after 5 seen seconds", async () => {
  const api = fakeApi(ROWS);
  api.modelAnswer = () => new Promise(() => {});
  const view = await mount(api);
  const clock = waitClock();
  try {
    const label = msg("artifacts.kit.ai.asking");
    const bar = () => !!view.host.querySelector(`[role="progressbar"][aria-label="${label}"]`);
    await click(button(view.host, msg("artifacts.kit.ai.suggest")));
    await press(view.host, "j");
    await clock.pass(5000);
    assert.ok(!bar(), "the other row asked nothing");
    await press(view.host, "k");
    await clock.pass(500);
    assert.ok(!bar(), "the user sees this wait for less than 5 seconds");
    const load = [...view.host.querySelectorAll('[role="status"]')].find((el) =>
      el.textContent?.includes(label),
    );
    assert.ok(load, "the suggestion's place has its bones");
    await clock.pass(5000);
    assert.ok(bar());
  } finally {
    clock.restore();
    view.unmount();
  }
});
