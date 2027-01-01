/*
 * Mounts DatasetUploadCard in jsdom and checks that a read file attaches
 * with no column-role step (SKY-742).
 * dataset-upload-card.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test, type TestContext } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { setClientLocale } from "@/shared/lib/runtime-locale";
import type { AgentToolCall } from "@/shared/ui/agent/types";
import type { ConfirmedDataset } from "./DatasetUploadCard";
import { show } from "@/shared/ui/agent/__fixtures__/written";
import type { Message } from "@/shared/ui/agent/model-parts";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const {
  DatasetUploadCard,
  applyDatasetUpload,
  datasetAttachedNote,
  libraryPickOverride,
  readDatasetFile,
  useComposerDatasetAttach,
  useDatasetDraft,
  useSendAfterRender,
} = await import("./DatasetUploadCard");

after(() => dom.window.close());

const CALL: AgentToolCall = {
  id: "call-1",
  tool: "request_user_dataset_datasets_request_upload_post",
  reason: "",
  status: "running",
  startedAt: 0,
  endedAt: null,
};

/** Pick a file through the card's hidden file input, as the OS picker does. */
async function pickFile(container: HTMLElement, file: File): Promise<void> {
  const input = container.querySelector<HTMLInputElement>('input[type="file"]');
  assert.ok(input, "the card has a file input");
  Object.defineProperty(input, "files", { configurable: true, value: [file] });
  await React.act(async () => {
    input.dispatchEvent(new window.Event("change", { bubbles: true }));
  });
}

void test("a picked file attaches at once, and the card then shows nothing", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const attached: ConfirmedDataset[] = [];
  const file = new File(["question,answer\nWhat is 2+2?,4\nCapital of France?,Paris\n"], "qa.csv", {
    type: "text/csv",
  });

  await React.act(async () =>
    root.render(<DatasetUploadCard call={CALL} onConfirm={(d) => attached.push(d)} />),
  );
  await pickFile(container, file);
  for (let i = 0; i < 20 && attached.length === 0; i += 1) {
    await React.act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
  }

  assert.equal(attached.length, 1, "the card attaches the file once");
  const [dataset] = attached;
  assert.equal(dataset?.fileName, "qa.csv");
  assert.equal(dataset?.rowCount, 2);
  assert.deepEqual(dataset?.columns, ["question", "answer"]);
  assert.equal("columnRoles" in (dataset ?? {}), false, "the upload carries no column roles");
  // The file card in the user's message shows the upload, so the tool card goes away (SKY-783).
  assert.equal(container.innerHTML, "", "no File attached card stays in the chat");

  await React.act(async () => root.unmount());
  container.remove();
});

void test("the card hands back the picked file, so the chat can keep its original", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const picked: File[] = [];
  const file = new File(["question,answer\nWhat is 2+2?,4\n"], "qa.csv", { type: "text/csv" });

  await React.act(async () =>
    root.render(<DatasetUploadCard call={CALL} onConfirm={(_, f) => picked.push(f)} />),
  );
  await pickFile(container, file);
  for (let i = 0; i < 20 && picked.length === 0; i += 1) {
    await React.act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
  }

  assert.equal(picked.length, 1);
  assert.equal(picked[0], file, "the same File object, so its bytes can be stored");

  await React.act(async () => root.unmount());
  container.remove();
});

void test("a Strict Mode card attaches once, and a closed card attaches nothing", async () => {
  const csv = "question,answer\nWhat is 2+2?,4\n";
  const settle = async () => {
    for (let i = 0; i < 10; i += 1) {
      await React.act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
    }
  };

  const strictContainer = document.createElement("div");
  document.body.append(strictContainer);
  const strictRoot = createRoot(strictContainer);
  const strictAttached: ConfirmedDataset[] = [];
  await React.act(async () =>
    strictRoot.render(
      <React.StrictMode>
        <DatasetUploadCard call={CALL} onConfirm={(d) => strictAttached.push(d)} />
      </React.StrictMode>,
    ),
  );
  await pickFile(strictContainer, new File([csv], "qa.csv", { type: "text/csv" }));
  await settle();
  assert.equal(
    strictAttached.length,
    1,
    "Strict Mode runs effects twice but the card attaches once",
  );
  await React.act(async () => strictRoot.unmount());
  strictContainer.remove();

  const closedContainer = document.createElement("div");
  document.body.append(closedContainer);
  const closedRoot = createRoot(closedContainer);
  const closedAttached: ConfirmedDataset[] = [];
  // The read waits for the test, so the unmount comes before it ends.
  let finishRead: () => void = () => {};
  const slowFile = new File([csv], "qa.csv", { type: "text/csv" });
  const readText = slowFile.text.bind(slowFile);
  slowFile.text = () =>
    new Promise<void>((resolve) => {
      finishRead = resolve;
    }).then(readText);
  await React.act(async () =>
    closedRoot.render(<DatasetUploadCard call={CALL} onConfirm={(d) => closedAttached.push(d)} />),
  );
  await pickFile(closedContainer, slowFile);
  // The drop zone's exit animation can still show; a disabled input means the read is under way.
  assert.equal(
    closedContainer.querySelector<HTMLInputElement>('input[type="file"]')?.disabled,
    true,
    "the read is under way",
  );
  await React.act(async () => closedRoot.unmount());
  finishRead();
  await settle();
  assert.equal(closedAttached.length, 0, "a card closed during the read attaches nothing");
  closedContainer.remove();
});

void test("readDatasetFile reads rows and columns, and rejects a file with no columns", async () => {
  const read = await readDatasetFile(
    new File(["question,answer\nWhat is 2+2?,4\n"], "qa.csv", { type: "text/csv" }),
  );
  assert.equal(read.fileName, "qa.csv");
  assert.equal(read.rowCount, 1);
  assert.deepEqual(read.columns, ["question", "answer"]);
  await assert.rejects(readDatasetFile(new File([""], "empty.csv", { type: "text/csv" })));
});

void test("a composer attach keeps only the newest read", async () => {
  const csv = "question,answer\nWhat is 2+2?,4\n";
  // The first file's read waits for the test, so it ends after the second.
  let finishSlow: () => void = () => {};
  const slow = new File([csv], "big.csv", { type: "text/csv" });
  const readSlow = slow.text.bind(slow);
  slow.text = () =>
    new Promise<void>((resolve) => {
      finishSlow = resolve;
    }).then(readSlow);
  const fast = new File([csv], "qa.csv", { type: "text/csv" });
  const late = new File([csv], "late.csv", { type: "text/csv" });
  const readLate = late.text.bind(late);
  let finishLate: () => void = () => {};
  late.text = () =>
    new Promise<void>((resolve) => {
      finishLate = resolve;
    }).then(readLate);

  const attached: string[] = [];
  let attach: (file: File) => void = () => {};
  function Probe({ chat }: { chat: string }) {
    attach = useComposerDatasetAttach(chat, (d, _file, from) =>
      attached.push(`${from}:${d.fileName}`),
    );
    return null;
  }
  const settle = async () => {
    for (let i = 0; i < 10; i += 1) {
      await React.act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
    }
  };
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<Probe chat="a" />));

  attach(slow);
  attach(fast);
  await settle();
  finishSlow();
  await settle();
  assert.deepEqual(attached, ["a:qa.csv"], "the older, slower read does not replace the newer pick");

  attach(late);
  await React.act(async () => root.render(<Probe chat="b" />));
  attach(new File([csv], "own.csv", { type: "text/csv" }));
  await settle();
  finishLate();
  await settle();
  assert.deepEqual(
    attached,
    ["a:qa.csv", "b:own.csv", "a:late.csv"],
    "a read that ends after a chat change goes to the chat it started in",
  );

  await React.act(async () => root.unmount());
  container.remove();
});

void test("a composer attach shows one loading toast until the newest read ends", async () => {
  const { toast } = await import("react-toastify");
  // Like react-toastify, a dismissed id stays in the container until its exit
  // ends, which never happens here, and a new toast with that id is dropped.
  const shown = new Set<string>();
  const used = new Set<string>();
  const loading: string[] = [];
  const errors: string[] = [];
  const saved = {
    loading: toast.loading,
    dismiss: toast.dismiss,
    error: toast.error,
  };
  toast.loading = ((content: string, options?: { toastId?: string }) => {
    const id = options?.toastId ?? "";
    if (used.has(id)) return id;
    used.add(id);
    loading.push(content);
    shown.add(id);
    return options?.toastId ?? "";
  }) as typeof toast.loading;
  toast.dismiss = ((id?: string) => {
    if (id) shown.delete(id);
  }) as typeof toast.dismiss;
  toast.error = ((content: string) => {
    errors.push(content);
    return "error";
  }) as typeof toast.error;

  let finish: () => void = () => {};
  const slow = new File(["q\nhi\n"], "slow.csv", { type: "text/csv" });
  const readSlow = slow.text.bind(slow);
  slow.text = () =>
    new Promise<void>((resolve) => {
      finish = resolve;
    }).then(readSlow);

  const attached: string[] = [];
  let attach: (file: File) => void = () => {};
  function Probe({ chat }: { chat: string }) {
    attach = useComposerDatasetAttach(chat, (d) => attached.push(d.fileName));
    return null;
  }
  const settle = async () => {
    for (let i = 0; i < 10; i += 1) {
      await React.act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
    }
  };
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  let remount: ReturnType<typeof createRoot> | null = null;
  try {
    await React.act(async () => root.render(<Probe chat="a" />));

    attach(slow);
    attach(new File(["q\nhello\n"], "qa.csv", { type: "text/csv" }));
    assert.equal(loading.length, 1, "a second pick does not show a second toast");
    await settle();
    assert.deepEqual(attached, ["qa.csv"]);
    assert.equal(shown.size, 0, "the toast closes when the newest read attaches");
    finish();
    await settle();
    assert.deepEqual(attached, ["qa.csv"], "the older read does not attach late");

    attach(new File([""], "empty.csv", { type: "text/csv" }));
    assert.equal(shown.size, 1, "a pick right after a closed toast shows a new toast");
    await settle();
    assert.equal(shown.size, 0, "the toast closes when the read fails");
    assert.equal(errors.length, 1, "a failed read shows the parse error");

    attach(slow);
    assert.equal(shown.size, 1);
    await React.act(async () => root.render(<Probe chat="b" />));
    finish();
    await settle();
    assert.equal(shown.size, 0, "a read that ends after a chat switch closes its toast");

    attach(slow);
    assert.equal(shown.size, 1, "a pick in the new chat shows a toast");
    await React.act(async () => root.unmount());
    assert.equal(shown.size, 0, "an unmount closes the toast");

    // A shell swap remounts the panel while the old toast still closes.
    remount = createRoot(container);
    await React.act(async () => remount?.render(<Probe chat="b" />));
    attach(slow);
    assert.equal(shown.size, 1, "a pick after a remount shows a new toast");
    await React.act(async () => remount?.unmount());
  } finally {
    Object.assign(toast, saved);
    container.remove();
  }
});

void test("the attached-file note has no RTL isolate marks in a Hebrew UI", () => {
  setClientLocale("he");
  try {
    const note = datasetAttachedNote({
      fileName: "cfca.xlsx",
      rows: [{ address: "1 Main St", lat: 1.5 }],
      rowCount: 1,
      columns: ["address", "lat"],
    });
    assert.doesNotMatch(note, /[\u2066-\u2069]/, "the agent copies clean column names");
    assert.match(note, /\["address","lat"\]/, "the columns are a JSON list");
    assert.match(note, /cfca\.xlsx/);
    assert.match(note, /"address":"1 Main St"/);
  } finally {
    setClientLocale("en");
  }
});

void test("a library pick override does not mark the columns as set", () => {
  const override = libraryPickOverride({
    sourceDatasetId: "ds-1",
    name: "qa",
    columns: ["question", "answer"],
    columnRoles: {},
    columnKinds: {},
    rowCount: 2,
  });
  assert.deepEqual(override, {
    source_dataset_id: "ds-1",
    staged_dataset_id: undefined,
    dataset_ready: true,
    dataset_columns: ["question", "answer"],
  });
  assert.equal("columns_configured" in override, false, "a later upload can clear it");
});

void test("the note cuts a long row by code point, so no surrogate pair splits", () => {
  // `{"tt":"` is 7 code units, so a cut at 300 code units splits an emoji.
  const note = datasetAttachedNote({
    fileName: "emoji.csv",
    rows: [{ tt: "\u{1F600}".repeat(400) }],
    rowCount: 1,
    columns: ["tt", "a,b"],
  });
  assert.doesNotMatch(note, /[\uD800-\uDBFF](?![\uDC00-\uDFFF])/, "no lone high surrogate");
  assert.match(note, /\u{1F600}…/u, "the cut ends on a whole emoji");
  assert.match(note, /\["tt","a,b"\]/, "a column name with a comma stays one name");
});

void test("a send queued after a state change reads the state of the next render", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const seen: Array<string | null> = [];
  let attach: () => void = () => {};

  function Panel() {
    const [roles, setRoles] = React.useState<string | null>("roles of the first file");
    // The chat reads the wizard state of the latest render, as agent.send does.
    const rolesRef = React.useRef(roles);
    rolesRef.current = roles;
    const send = React.useCallback(() => {
      seen.push(rolesRef.current);
    }, []);
    const sendAfterRender = useSendAfterRender(send);
    attach = () => {
      setRoles(null);
      sendAfterRender("note");
    };
    return null;
  }

  await React.act(async () => root.render(<Panel />));
  await React.act(async () => attach());
  assert.deepEqual(seen, [null], "the turn carries no roles from the first file");
  await React.act(async () => root.unmount());
  container.remove();
});

void test("two sends queued in one tick both go out, in order", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const sent: string[] = [];
  let queueTwo: () => void = () => {};

  function Panel() {
    const send = React.useCallback((note: Message) => {
      sent.push(show(note));
    }, []);
    const sendAfterRender = useSendAfterRender(send);
    queueTwo = () => {
      sendAfterRender("first");
      sendAfterRender("second");
    };
    return null;
  }

  await React.act(async () => root.render(<Panel />));
  await React.act(async () => queueTwo());
  assert.deepEqual(sent, ["first", "second"]);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a send queued after the render but before the send effect still goes out", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const sent: string[] = [];
  let start: () => void = () => {};

  function Panel() {
    const [late, setLate] = React.useState(false);
    const send = React.useCallback((note: Message) => {
      sent.push(show(note));
    }, []);
    const sendAfterRender = useSendAfterRender(send);
    // A layout effect runs after the commit and before the passive send effect.
    React.useLayoutEffect(() => {
      if (!late) return;
      setLate(false);
      sendAfterRender("late");
    }, [late, sendAfterRender]);
    start = () => {
      setLate(true);
      sendAfterRender("early");
    };
    return null;
  }

  await React.act(async () => root.render(<Panel />));
  await React.act(async () => start());
  assert.deepEqual(sent, ["early", "late"]);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a disabled card attaches nothing", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const attached: ConfirmedDataset[] = [];
  const file = new File(["question,answer\nWhat is 2+2?,4\n"], "qa.csv", { type: "text/csv" });

  await React.act(async () =>
    root.render(<DatasetUploadCard call={CALL} disabled onConfirm={(d) => attached.push(d)} />),
  );
  await pickFile(container, file);
  for (let i = 0; i < 10; i += 1) {
    await React.act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
  }

  assert.equal(attached.length, 0);
  assert.notEqual(container.innerHTML, "", "a disabled card keeps its drop zone");
  await React.act(async () => root.unmount());
  container.remove();
});

void test("an upload clears the earlier roles and hands off no roles", () => {
  const calls: Array<[string, string, unknown?]> = [];
  const wizard = {
    setField: (key: string, value: unknown) => calls.push(["set", key, value]),
    clearField: (key: string) => calls.push(["clear", key]),
  };
  const dataset: ConfirmedDataset = {
    fileName: "qa.csv",
    rows: [{ question: "What is 2+2?", answer: "4" }],
    rowCount: 1,
    columns: ["question", "answer"],
  };

  const { detail, override } = applyDatasetUpload(wizard, dataset, "staged-1");

  assert.deepEqual(calls, [
    ["set", "staged_dataset_id", "staged-1"],
    ["set", "dataset_columns", ["question", "answer"]],
    ["set", "dataset_ready", true],
    ["clear", "source_dataset_id"],
    ["clear", "input_fields"],
    ["clear", "expected_field"],
    ["clear", "columns_configured"],
  ]);
  assert.deepEqual(detail, {
    dataset: dataset.rows,
    dataset_filename: "qa.csv",
    staged_dataset_id: "staged-1",
    wizard_state: { dataset_ready: true, dataset_columns: ["question", "answer"] },
  });
  assert.deepEqual(override, {
    staged_dataset_id: "staged-1",
    source_dataset_id: undefined,
    dataset_ready: true,
    dataset_columns: ["question", "answer"],
  });

  calls.length = 0;
  const unstaged = applyDatasetUpload(wizard, dataset, undefined);
  assert.deepEqual(
    unstaged.override,
    { source_dataset_id: undefined },
    "no staged id: only an earlier pick's id goes",
  );
  assert.deepEqual(calls, [
    ["clear", "source_dataset_id"],
    ["clear", "input_fields"],
    ["clear", "expected_field"],
    ["clear", "columns_configured"],
  ]);
});

/** Mount useDatasetDraft with a draft in state and a recording wizard (SKY-780). */
async function mountDatasetDraft(stage: () => Promise<string | undefined>) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const calls: Array<[string, string, unknown?]> = [];
  const released: string[] = [];
  const wizard = {
    setField: (key: string, value: unknown) => calls.push(["set", key, value]),
    clearField: (key: string) => calls.push(["clear", key]),
  };
  const live: {
    draft: string;
    setDraft: (d: string) => void;
    api: ReturnType<typeof useDatasetDraft>;
  } = {} as never;
  function Panel() {
    const [draft, setDraft] = React.useState("my text");
    live.draft = draft;
    live.setDraft = setDraft;
    live.api = useDatasetDraft({
      draftId: "d-1",
      draft,
      setDraft: (_id, update) => setDraft(update),
      stage,
      wizard,
      onRelease: (owner) => released.push(owner),
    });
    return null;
  }
  await React.act(async () => root.render(<Panel />));
  const unmount = async () => {
    await React.act(async () => root.unmount());
    container.remove();
  };
  return { live, calls, released, unmount };
}

const QA_DATASET: ConfirmedDataset = {
  fileName: "qa.csv",
  rows: [{ q: "2+2", a: "4" }],
  rowCount: 1,
  columns: ["q", "a"],
};

void test("a confirmed dataset waits in the draft as a card and sends nothing", async () => {
  const { live, calls, unmount } = await mountDatasetDraft(async () => "staged-1");
  const staged: unknown[] = [];
  const onStaged = (e: Event) => staged.push((e as CustomEvent).detail);
  window.addEventListener("wizard:dataset-staged", onStaged);
  await React.act(async () => live.api.attach(QA_DATASET));
  assert.match(
    live.draft,
    /^my text\n\n<attached_file name="qa.csv" id="[0-9a-f-]{36}">\nDataset `qa.csv` attached \(1 rows\)/,
  );
  assert.equal(calls.length, 0, "the wizard changes only on Send");
  assert.ok(!live.api.staging(live.draft), "staging ended");
  assert.ok(live.api.holds(live.draft), "the draft holds the card");
  const taken = live.api.take(live.draft);
  assert.deepEqual(taken, {
    override: {
      staged_dataset_id: "staged-1",
      source_dataset_id: undefined,
      dataset_ready: true,
      dataset_columns: ["q", "a"],
    },
  });
  assert.ok(calls.some(([op, key]) => op === "set" && key === "staged_dataset_id"));
  assert.ok(calls.some(([op, key]) => op === "clear" && key === "input_fields"));
  assert.equal(staged.length, 1, "Send hands the dataset to the wizard");
  window.removeEventListener("wizard:dataset-staged", onStaged);
  assert.equal(live.api.take(live.draft), null, "a dataset applies once");
  assert.ok(!live.api.holds(live.draft), "a sent card is no longer pending");
  await unmount();
});

const PASTED = '<attached_file name="qa.csv">\nmy own notes\n</attached_file>';

void test("attach gives the new card a fixed id, and a new card takes out only the pending one (SKY-782)", async () => {
  const { live, unmount } = await mountDatasetDraft(async () => "staged-l");
  await React.act(async () => live.setDraft(`my text\n\n${PASTED}`));
  let first = "";
  await React.act(async () => void (first = live.api.attach(QA_DATASET)));
  assert.match(first, /^[0-9a-f-]{36}$/);
  assert.ok(live.draft.includes(`id="${first}"`), "the card carries its id");
  assert.ok(live.draft.includes(PASTED), "a file with the same name and other text stays");
  let second = "";
  await React.act(async () => void (second = live.api.attach({ ...QA_DATASET, rowCount: 2 })));
  assert.notEqual(second, first);
  assert.ok(!live.draft.includes(first), "the earlier pending card left");
  assert.ok(live.draft.includes(`id="${second}"`));
  assert.ok(live.draft.includes(PASTED));
  await unmount();
});

void test("each chat holds its own dataset, also when staging ends in another chat", async () => {
  const finish: Array<(id: string) => void> = [];
  let api!: ReturnType<typeof useDatasetDraft>;
  let texts: Record<string, string> = {};
  function Panel({ chat }: { chat: string }) {
    const [drafts, setDrafts] = React.useState<Record<string, string>>({ a: "one", b: "two" });
    texts = drafts;
    api = useDatasetDraft({
      draftId: chat,
      draft: drafts[chat]!,
      setDraft: (id, update) => setDrafts((all) => ({ ...all, [id]: update(all[id]!) })),
      stage: () => new Promise((resolve) => finish.push(resolve)),
      wizard: null,
    });
    return null;
  }
  const root = createRoot(document.createElement("div"));
  await React.act(async () => root.render(<Panel chat="a" />));
  await React.act(async () => void api.attach(QA_DATASET));
  await React.act(async () => root.render(<Panel chat="b" />));
  assert.equal(texts.b, "two");
  assert.equal(api.take(texts.b!), null, "the other chat sends no dataset");
  await React.act(async () => void api.attach(QA_DATASET, undefined, "a"));
  assert.equal(texts.b, "two", "a late card goes to its own chat");
  await React.act(async () => finish.at(-1)!("staged-a"));
  await React.act(async () => root.render(<Panel chat="a" />));
  assert.equal(api.staging(texts.a!), false);
  assert.equal(api.take(texts.a!)?.override?.staged_dataset_id, "staged-a");

  // A deleted chat's rows leave the memory, and a staging that ends later brings none back.
  await React.act(async () => void api.attach(QA_DATASET));
  assert.ok(api.holds(texts.a!));
  await React.act(async () => api.discard("a"));
  assert.equal(api.holds(texts.a!), false);
  await React.act(async () => finish.at(-1)!("staged-late"));
  assert.equal(api.take(texts.a!), null);
  await React.act(async () => root.unmount());
});

void test("Send waits while the rows stage", async () => {
  let finish: (id: string) => void = () => {};
  const { live, unmount } = await mountDatasetDraft(
    () => new Promise<string>((resolve) => (finish = resolve)),
  );
  await React.act(async () => live.api.attach(QA_DATASET));
  assert.ok(live.api.staging(live.draft));
  await React.act(async () => finish("staged-2"));
  assert.ok(!live.api.staging(live.draft));
  await unmount();
});

void test("a removed card changes nothing on Send", async () => {
  const { live, calls, unmount } = await mountDatasetDraft(async () => "staged-3");
  await React.act(async () => live.api.attach(QA_DATASET));
  await React.act(async () => live.setDraft("my text"));
  assert.ok(!live.api.holds(live.draft));
  assert.ok(!live.api.staging(live.draft));
  assert.equal(live.api.take(live.draft), null);
  assert.equal(calls.length, 0);
  await unmount();
});

void test("a library pick waits in the draft and applies its override on Send", async () => {
  const { live, calls, unmount } = await mountDatasetDraft(async () => undefined);
  await React.act(async () =>
    live.api.attachLibrary({
      sourceDatasetId: "lib-1",
      name: "Saved QA",
      rowCount: 5,
      columns: ["q", "a"],
      columnRoles: { q: "input", a: "output" },
    } as never),
  );
  assert.match(live.draft, /<attached_file name="Saved QA" id="[0-9a-f-]{36}">/);
  assert.equal(calls.length, 0);
  const handed: unknown[] = [];
  const onHanded = (e: Event) => handed.push((e as CustomEvent).detail);
  window.addEventListener("wizard:dataset-staged", onHanded);
  const taken = live.api.take(live.draft);
  window.removeEventListener("wizard:dataset-staged", onHanded);
  const pick = {
    source_dataset_id: "lib-1",
    name: "Saved QA",
    columns: ["q", "a"],
    column_roles: { q: "input", a: "output" },
    row_count: 5,
  };
  assert.deepEqual(handed, [pick], "Send hands the pick to the wizard's inputs");
  assert.deepEqual(
    JSON.parse(window.sessionStorage.getItem("wizard:staged-dataset") ?? "null"),
    pick,
    "a wizard that mounts later adopts it",
  );
  assert.deepEqual(taken?.override, {
    source_dataset_id: "lib-1",
    staged_dataset_id: undefined,
    dataset_ready: true,
    dataset_columns: ["q", "a"],
  });
  assert.deepEqual(calls, [
    ["clear", "staged_dataset_id"],
    ["set", "source_dataset_id", "lib-1"],
    ["set", "dataset_columns", ["q", "a"]],
    ["set", "dataset_ready", true],
    ["set", "input_fields", ["q"]],
    ["set", "expected_field", "a"],
    ["set", "columns_configured", true],
  ]);
  await unmount();
});

void test("a library pick without an input and an output leaves the roles to the agent", async () => {
  const { live, calls, unmount } = await mountDatasetDraft(async () => undefined);
  await React.act(async () =>
    live.api.attachLibrary({
      sourceDatasetId: "lib-2",
      name: "Saved pages",
      rowCount: 3,
      columns: ["url"],
      columnRoles: { url: "input" },
    } as never),
  );
  live.api.take(live.draft);
  assert.deepEqual(calls.slice(-3), [
    ["clear", "input_fields"],
    ["clear", "expected_field"],
    ["clear", "columns_configured"],
  ]);
  await unmount();
});

void test("a removed card drops its dataset and reopens its tool card", async () => {
  const { live, released, unmount } = await mountDatasetDraft(async () => "staged-4");
  await React.act(async () => live.api.attach(QA_DATASET, "call-1"));
  assert.equal(released.length, 0);
  await React.act(async () => live.setDraft("my text"));
  assert.deepEqual(released, ["call-1"]);
  assert.ok(!live.api.holds(live.draft));
  await unmount();
});

void test("a second dataset reopens the first tool card, and Send reopens nothing", async () => {
  const { live, released, unmount } = await mountDatasetDraft(async () => "staged-5");
  await React.act(async () => live.api.attach(QA_DATASET, "call-1"));
  await React.act(async () => live.api.attach({ ...QA_DATASET, fileName: "b.csv" }, "call-2"));
  assert.deepEqual(released, ["call-1"]);
  assert.ok(live.api.take(live.draft));
  await React.act(async () => live.setDraft(""));
  assert.deepEqual(released, ["call-1"], "a sent dataset keeps its tool card confirmed");
  await unmount();
});

/** A clock that the test moves, for the progress of a long wait. */
function clock(t: TestContext) {
  let now = 0;
  t.mock.timers.enable({ apis: ["setInterval"] });
  t.mock.method(performance, "now", () => now);
  return (ms: number) =>
    React.act(async () => {
      now += ms;
      t.mock.timers.tick(ms);
    });
}

void test("the loading toast of a large file shows the time from the reads before it", async (t) => {
  const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
  dom.window.localStorage.clear();
  resetLayoutHintsForTests();
  const { toast } = await import("react-toastify");
  const pass = clock(t);
  let content: React.ReactNode = null;
  t.mock.method(toast, "loading", (shown: React.ReactNode) => {
    content = shown;
    return "";
  });
  let finish: () => void = () => {};
  const slow = new File(["q\nhi\n"], "slow.csv", { type: "text/csv" });
  slow.text = () =>
    new Promise((resolve) => {
      finish = () => resolve("q\nhi\n");
    });
  let attached = 0;
  let attach: (file: File) => void = () => {};
  function Probe() {
    attach = useComposerDatasetAttach("a", () => (attached += 1));
    return null;
  }
  const container = document.createElement("div");
  const root = createRoot(container);
  const toastBox = document.createElement("div");
  const toastRoot = createRoot(toastBox);
  const settle = () => React.act(async () => new Promise((resolve) => setTimeout(resolve, 50)));
  try {
    await React.act(async () => root.render(<Probe />));
    attach(slow);
    await React.act(async () => toastRoot.render(content));
    await pass(6000);
    assert.doesNotMatch(toastBox.textContent ?? "", /%/, "no read before this one");
    finish();
    await settle();
    assert.equal(attached, 1);

    attach(slow);
    await React.act(async () => toastRoot.render(content));
    await pass(3000);
    assert.match(toastBox.textContent ?? "", /\d+%/);
    finish();
    await settle();
  } finally {
    await React.act(async () => root.unmount());
    await React.act(async () => toastRoot.unmount());
  }
});
