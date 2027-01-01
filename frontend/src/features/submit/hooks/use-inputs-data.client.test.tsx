/*
 * node --test cannot load .tsx, so use-inputs-data.render.test.ts runs this
 * file through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { toast } from "react-toastify";

import type { DatasetSummary } from "@/shared/lib/api";
import type { InputsSlice, WizardV2Context, WizardV2State } from "../lib/wizard-v2";
import type { InputsDataState } from "./use-inputs-data";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});

const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { initialWizardV2State } = await import("../lib/wizard-v2");
const { loadStagedRows, useInputsData } = await import("./use-inputs-data");
const { expectedWait } = await import("@/shared/lib/wait-estimate");

after(() => dom.window.close());

/** Each fetch the page sends; the test answers it later through `answer`. */
let calls: Array<{ url: string; answer: (status: number, body: unknown) => void }> = [];
globalThis.fetch = ((input: RequestInfo | URL) =>
  new Promise<Response>((resolve) => {
    calls.push({
      url: String(input),
      answer: (status, body) =>
        resolve(
          new Response(JSON.stringify(body), {
            status,
            headers: { "Content-Type": "application/json" },
          }),
        ),
    });
  })) as typeof fetch;

function call(i: number) {
  const sent = calls[i];
  assert.ok(sent, `fetch ${i} was not sent`);
  return sent;
}

const toasts: string[] = [];
toast.error = ((text: unknown) => {
  toasts.push(String(text));
  return "";
}) as typeof toast.error;

const settle = () => act(async () => new Promise((r) => setTimeout(r, 0)));

function rowsBody(id: string) {
  return { columns: ["q", "answer"], rows: [{ q: `${id} question`, answer: "yes" }] };
}

/** Mount the hook on a reference dataset; returns the live inputs and hook state. */
async function mount(reference: Partial<InputsSlice>) {
  let state: WizardV2State = initialWizardV2State("expert");
  state = { ...state, inputs: { ...state.inputs, mode: "pairs", ...reference } };
  const live: {
    inputs: InputsSlice;
    data: InputsDataState | null;
    patch: (p: Partial<InputsSlice>) => void;
  } = {
    inputs: state.inputs,
    data: null,
    patch: () => {},
  };
  function Harness() {
    const [s, setS] = React.useState(state);
    const patchInputs = React.useCallback(
      (p: Partial<InputsSlice>) => setS((prev) => ({ ...prev, inputs: { ...prev.inputs, ...p } })),
      [],
    );
    live.inputs = s.inputs;
    live.patch = patchInputs;
    live.data = useInputsData({ state: s, patchInputs } as unknown as WizardV2Context);
    return null;
  }
  const root = createRoot(document.createElement("div"));
  await act(async () => root.render(<Harness />));
  return { live, unmount: () => act(async () => root.unmount()) };
}

const reference = (id: string): Partial<InputsSlice> => ({
  sourceDatasetId: id,
  datasetLabel: id,
  columns: ["q", "answer"],
  rowCount: 40,
  sampleRows: [],
});

void test("a library reference fetches its first rows once per dataset id (SKY-1197)", async () => {
  calls = [];
  const { live, unmount } = await mount(reference("ds-1"));
  assert.equal(calls.length, 1);
  assert.match(call(0).url, /\/datasets\/library\/ds-1\/rows$/);
  // A re-render with the same id sends no second fetch.
  await act(async () => live.patch({ rationale: "x" }));
  assert.equal(calls.length, 1);
  call(0).answer(200, rowsBody("ds-1"));
  await settle();
  assert.deepEqual(live.inputs.sampleRows, [{ q: "ds-1 question", answer: "yes" }]);
  await act(async () => live.patch({ rationale: "y" }));
  assert.equal(calls.length, 1);
  await unmount();
});

void test("rows for an earlier dataset id do not land after the id changes (SKY-1197)", async () => {
  calls = [];
  const { live, unmount } = await mount(reference("ds-1"));
  await act(async () => live.patch(reference("ds-2")));
  assert.equal(calls.length, 2);
  assert.match(call(1).url, /\/datasets\/library\/ds-2\/rows$/);
  call(0).answer(200, rowsBody("ds-1"));
  await settle();
  assert.deepEqual(live.inputs.sampleRows, []);
  call(1).answer(200, rowsBody("ds-2"));
  await settle();
  assert.deepEqual(live.inputs.sampleRows, [{ q: "ds-2 question", answer: "yes" }]);
  await unmount();
});

void test("rows that arrive after Clear do not land (SKY-1197)", async () => {
  calls = [];
  const { live, unmount } = await mount(reference("ds-1"));
  await act(async () => live.data?.clear());
  call(0).answer(200, rowsBody("ds-1"));
  await settle();
  assert.equal(live.inputs.sourceDatasetId, null);
  assert.deepEqual(live.inputs.sampleRows, []);
  assert.equal(calls.length, 1);
  await unmount();
});

void test("a staged dataset with no rows, or a failed load, shows an error toast (SKY-1197)", async () => {
  for (const [status, body] of [
    [200, { staged_dataset_id: "st-1", columns: [], rows: [], row_count: 0 }],
    [500, { detail: "boom" }],
  ] as const) {
    calls = [];
    toasts.length = 0;
    const loading = loadStagedRows("st-1", () => true);
    await settle();
    assert.match(call(0).url, /\/datasets\/staged\/st-1$/);
    call(0).answer(status, body);
    assert.equal(await loading, null, `status ${status}`);
    assert.equal(toasts.length, 1, `status ${status}`);
    assert.match(toasts[0] ?? "", /submit\.v2\.inputs\.staged_error|did not load/);
  }
});

void test("a staged dataset that loads returns its rows, and no toast shows once unmounted (SKY-1197)", async () => {
  calls = [];
  toasts.length = 0;
  const loading = loadStagedRows("st-2", () => true);
  await settle();
  call(0).answer(200, { staged_dataset_id: "st-2", columns: [], rows: [{ a: 1 }], row_count: 1 });
  assert.deepEqual(await loading, { rows: [{ a: 1 }], columns: ["a"] });
  const gone = loadStagedRows("st-3", () => false);
  await settle();
  call(1).answer(200, { staged_dataset_id: "st-3", columns: [], rows: [], row_count: 0 });
  assert.equal(await gone, null);
  assert.equal(toasts.length, 0);
});

const dataset = (id: string) => ({ id, name: id }) as DatasetSummary;

void test("only the last picked dataset lands, and the step loads until it does", async () => {
  calls = [];
  const { live, unmount } = await mount({});
  await act(async () => void live.data?.handlePickDataset(dataset("ds-a")));
  await act(async () => void live.data?.handlePickDataset(dataset("ds-b")));
  assert.equal(calls.length, 2);
  // The first pick answers while the second still loads.
  call(0).answer(200, rowsBody("ds-a"));
  await settle();
  assert.equal(live.data?.loading, true);
  assert.equal(live.inputs.datasetLabel, null);
  call(1).answer(200, rowsBody("ds-b"));
  await settle();
  assert.equal(live.data?.loading, false);
  assert.equal(live.inputs.datasetLabel, "ds-b");
  await unmount();
});

void test("Clear stops a running load, and its rows do not land", async () => {
  calls = [];
  const { live, unmount } = await mount({});
  await act(async () => void live.data?.handlePickDataset(dataset("ds-a")));
  assert.equal(live.data?.loading, true);
  await act(async () => live.data?.clear());
  assert.equal(live.data?.loading, false);
  call(0).answer(200, rowsBody("ds-a"));
  await settle();
  assert.equal(live.inputs.datasetLabel, null);
  assert.deepEqual(live.data?.rows, []);
  await unmount();
});

void test("a load teaches its own time only, and a cleared load teaches nothing", async () => {
  let now = 0;
  const clock = mock.method(performance, "now", () => now);
  const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
  dom.window.localStorage.clear();
  resetLayoutHintsForTests();
  calls = [];
  const { live, unmount } = await mount({});
  try {
    await act(async () => void live.data?.handlePickDataset(dataset("ds-a")));
    now += 5000;
    await act(async () => live.data?.clear());
    assert.equal(expectedWait("submit-inputs-library"), null);

    await act(async () => void live.data?.handlePickDataset(dataset("ds-a")));
    now += 5000;
    // The second pick starts its own clock.
    await act(async () => void live.data?.handlePickDataset(dataset("ds-b")));
    now += 2000;
    call(2).answer(200, rowsBody("ds-b"));
    await settle();
    assert.equal(live.data?.loading, false);
    assert.equal(expectedWait("submit-inputs-library"), 2000);
  } finally {
    await unmount();
    clock.mock.restore();
  }
});
