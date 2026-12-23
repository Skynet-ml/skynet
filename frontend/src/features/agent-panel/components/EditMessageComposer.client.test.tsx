/*
 * Mounts a chat with its composer and edits a sent message in jsdom.
 * EditMessageComposer.render.test.ts runs this file through jiti inside
 * `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { TextSelection } from "prosemirror-state";
import type { EditorView } from "prosemirror-view";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { joinLineComments } from "@/shared/ui/agent/line-comments";
import { attachedFile, joinPastes, splitPastes } from "@/shared/ui/agent/pasted-text";
import { parseMarkdown, serializeMarkdown } from "@/shared/ui/agent/rich-markdown/markdown";
import type { SlashCommand } from "@/shared/ui/agent/slash-commands";
import type { AgentMessage } from "@/shared/ui/agent/types";
import type { EditOptions } from "../hooks/use-generalist-agent";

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
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  // The media tiles and the viewer need these.
  MutationObserver: dom.window.MutationObserver,
  CustomEvent: dom.window.CustomEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) =>
  ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} }) as never;
// The panel's icon and card libraries read these from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  // A Node BroadcastChannel with a listener keeps the process alive after the tests.
  BroadcastChannel: undefined,
});
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
// ProseMirror measures the caret; jsdom has no layout, so every box is empty.
const emptyRect = () => ({ x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 });
for (const proto of [dom.window.Range.prototype, dom.window.Element.prototype] as never[]) {
  Object.assign(proto, { getClientRects: () => [], getBoundingClientRect: emptyRect });
}
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");

let uploads = 0;
let uploadsFail = false;
let uploadsWait: Promise<void> | null = null;
const deleted: string[] = [];
globalThis.fetch = (async (url: string, init?: RequestInit) => {
  if (init?.method === "DELETE") {
    deleted.push(url);
    return new Response(null, { status: 204 });
  }
  if (!init?.method || init.method === "GET") {
    return new Response(new Uint8Array(3), { headers: { "content-type": "image/png" } });
  }
  const form = init.body as FormData;
  const file = form.get("file") as File;
  uploads += 1;
  if (uploadsFail) return new Response(null, { status: 503 });
  const id = `new-${uploads}`;
  await uploadsWait;
  const kind = form.get("original") === "true" ? "document" : "image";
  return Response.json({ id, name: file.name, kind });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { ToastContainer, toast } = await import("react-toastify");
const { Composer } = await import("@/shared/ui/agent/composer");
const { ChatTranscript } = await import("@/shared/ui/agent/chat-transcript");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { UserPrefsProvider } = await import("@/features/settings/hooks/use-user-prefs");
const { EditMessageComposer } = await import("./EditMessageComposer");

after(() => dom.window.close());

const notes: string[] = [];
toast.info = ((text: string) => (notes.push(text), "")) as typeof toast.info;
toast.error = ((text: string) => (notes.push(text), "")) as typeof toast.error;

const commands: SlashCommand[] = [
  { name: "settings", description: "Settings" },
  {
    name: "model",
    argHint: "<model>",
    description: "Model",
    options: [{ value: "a", label: "A" }],
  },
  { name: "new", description: "New chat" },
];
const skills = [
  { name: "review", description: "Review the change" },
  { name: "deploy", description: "Deploy" },
] as unknown as React.ComponentProps<typeof Composer>["skills"];
const models = [
  { value: "codex-cli/gpt", label: "GPT", name: "GPT", group: "g" },
  { value: "claude-cli/opus", label: "Opus", name: "Opus", group: "g" },
] as unknown as React.ComponentProps<typeof Composer>["models"];

interface Saved {
  index: number;
  content: string;
  options: EditOptions;
}
type EditorElement = HTMLElement & { pmView: EditorView };

/** The panel's part of an edit: a transcript, and the chat's own composer under it. */
async function mountChat(
  message: Partial<AgentMessage>,
  over: Partial<React.ComponentProps<typeof EditMessageComposer>> = {},
) {
  const saved: Saved[] = [];
  const ran: string[] = [];
  let mainDraft = "";
  let refuse = false;
  const messages = [
    { role: "user", content: "", ...message },
    { role: "user", content: "later" },
  ] as AgentMessage[];
  function Chat({ chat, busy }: { chat: string; busy: boolean }) {
    const [draft, setDraft] = React.useState("half written");
    React.useEffect(() => {
      mainDraft = draft;
    }, [draft]);
    return (
      <>
        <ChatTranscript
          key={chat}
          messages={messages}
          streaming={false}
          editAndResend={() => assert.fail("the text-only editor must not save")}
          renderEditor={(index, close) => (
            <EditMessageComposer
              message={messages[index]!}
              messages={messages}
              onSave={(content, options) => {
                if (refuse) return false;
                saved.push({ index, content, options });
              }}
              onClose={close}
              busy={busy}
              compacting={false}
              webChat={false}
              stageDataset={async () => "staged"}
              wizard={null}
              mentions={["src/app.ts"]}
              skills={skills}
              models={models}
              commands={commands}
              runCommand={(command, arg) => ran.push(`${command.name}:${arg}`)}
              barEnd={<span data-controls="" />}
              {...over}
            />
          )}
        />
        <div data-main="">
          <Composer
            value={draft}
            onChange={setDraft}
            onSubmit={() => assert.fail("the chat's composer must not send")}
            onStop={() => {}}
            streaming={false}
            skills={skills}
          />
        </div>
      </>
    );
  }
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const render = (props: { chat: string; busy: boolean }) =>
    React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <UserPrefsProvider>
            <Chat {...props} />
            <ToastContainer />
          </UserPrefsProvider>
        </LocaleProvider>,
      ),
    );
  notes.length = 0;
  deleted.length = 0;
  uploads = 0;
  await render({ chat: "one", busy: false });
  const editButton = container.querySelector<HTMLElement>('[aria-label="Edit and resend"]');
  assert.ok(editButton, "the message has an edit button");
  await React.act(async () => editButton.click());
  await flush();
  const forms = () => [...container.querySelectorAll("form")];
  const form = () => forms().find((f) => !f.closest("[data-main]")) ?? null;
  const editor = () => form()!.querySelector(".ProseMirror") as EditorElement;
  return {
    container,
    saved,
    ran,
    render,
    form,
    editor,
    refuse: (value: boolean) => (refuse = value),
    mainDraft: () => mainDraft,
    text: () => serializeMarkdown(editor().pmView.state.doc),
    button: (label: string) =>
      [...form()!.querySelectorAll("button")].find(
        (b) => b.textContent === label || b.getAttribute("aria-label") === label,
      ),
    press: (key: string) =>
      React.act(async () => {
        editor().dispatchEvent(
          new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }),
        );
      }),
    type: (text: string) =>
      React.act(async () => {
        const view = editor().pmView;
        const { content } = parseMarkdown(text);
        const tr = view.state.tr.replaceWith(0, view.state.doc.content.size, content);
        view.dispatch(tr.setSelection(TextSelection.atEnd(tr.doc)));
      }),
    paste: (files: File[]) =>
      React.act(async () => {
        const event = new dom.window.Event("paste", { bubbles: true, cancelable: true });
        Object.defineProperty(event, "clipboardData", {
          value: { getData: () => "", files, items: [], types: ["Files"] },
        });
        editor().dispatchEvent(event);
      }),
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

const flush = () => React.act(() => new Promise<void>((resolve) => setTimeout(resolve, 30)));
const image = (id: string) => ({ id, name: `${id}.png`, kind: "image" as const, url: "/i" });

void test("an edit opens with the skill, tag, files and comments of the message, and sends them all", async () => {
  const card = attachedFile("my report.pdf", "path: attachments/doc/report.pdf\nPDF text");
  const typed = joinPastes({ text: "$review the change", files: [card], pastes: [] });
  const chat = await mountChat({
    content: joinLineComments(typed, [{ path: "a.ts", line: 3, text: "why?" }]),
    media: [
      image("old"),
      { id: "doc", name: "my report.pdf", kind: "document", url: "/d", card: card.id },
    ],
    modelTags: [{ value: "codex-cli/gpt", label: "GPT" }],
  });
  assert.equal(chat.text(), "$review the change", "the blocks are cards, not text");
  assert.equal(chat.form()!.querySelectorAll("[data-model-tag]").length, 1);
  assert.match(chat.form()!.textContent!, /report\.pdf/);
  assert.match(chat.form()!.textContent!, /why\?/);
  assert.ok(chat.form()!.querySelector("[data-controls]"), "mode and model controls show");
  await chat.press("Enter");
  assert.equal(chat.saved.length, 1);
  const { index, content, options } = chat.saved[0]!;
  assert.equal(index, 0);
  assert.match(content, /^\$review the change/);
  assert.match(content, /<line_comment path="a\.ts" line="3">\nwhy\?/);
  assert.equal(splitPastes(content).files[0]!.id, card.id);
  assert.ok(content.includes("path: attachments/doc/report.pdf\n"), "the stored path stays");
  assert.deepEqual(
    options.media!.map((m) => [m.id, m.kind]),
    [
      ["old", "image"],
      ["doc", "document"],
    ],
  );
  assert.equal(uploads, 0, "no file of the message uploads again");
  assert.deepEqual(deleted, []);
  assert.deepEqual(options.modelTags, [{ value: "codex-cli/gpt", label: "GPT" }]);
  assert.equal(chat.form(), null, "the edit closed");
  assert.equal(chat.mainDraft(), "half written");
  await chat.unmount();
});

void test("@ picks a skill and tags a model in an edit", async () => {
  const chat = await mountChat({ content: "old words" });
  await chat.type("@dep");
  await chat.press("Enter");
  assert.equal(chat.text().trim(), "$deploy");
  assert.equal(chat.saved.length, 0, "the pick does not send");
  await chat.type("$deploy it @Opu");
  await chat.press("Enter");
  assert.equal(chat.form()!.querySelectorAll("[data-model-tag]").length, 1);
  await chat.press("Enter");
  assert.match(chat.saved[0]!.content, /^\$deploy it/);
  assert.equal(chat.saved[0]!.options.modelTags![0]!.value, "claude-cli/opus");
  await chat.unmount();
});

void test("a command runs in an edit and the message comes back; one that leaves the chat does not run", async () => {
  const chat = await mountChat({ content: "old words" });
  await chat.type("/settings");
  await chat.press("Enter");
  assert.deepEqual(chat.ran, ["settings:"]);
  assert.equal(chat.text(), "old words");
  await chat.type("/new");
  await chat.press("Enter");
  assert.deepEqual(chat.ran, ["settings:"]);
  assert.match(notes.join(), /\/new/);
  assert.equal(chat.text(), "old words");
  assert.equal(chat.saved.length, 0);
  await chat.unmount();
});

void test("a removed file stays out, and a pasted one goes with the edit", async () => {
  const chat = await mountChat({ content: "look", media: [image("old")] });
  const remove = [...chat.form()!.querySelectorAll("button")].find((b) =>
    /remove/i.test(b.getAttribute("aria-label") ?? ""),
  )!;
  await React.act(async () => remove.click());
  await chat.paste([new File([new Uint8Array(3)], "fresh.png", { type: "image/png" })]);
  await flush();
  await chat.press("Enter");
  assert.deepEqual(
    chat.saved[0]!.options.media!.map((m) => m.name),
    ["fresh.png"],
  );
  await chat.unmount();
});

void test("the message's files need no upload, and a failed added file holds the edit", async () => {
  uploadsFail = true;
  const card = attachedFile("report.pdf", "path: attachments/doc/report.pdf\nPDF text");
  const chat = await mountChat({
    content: joinPastes({ text: "look", files: [card], pastes: [] }),
    media: [
      image("old"),
      { id: "doc", name: "report.pdf", kind: "document", url: "", card: card.id },
    ],
  });
  await chat.paste([new File([new Uint8Array(3)], "fresh.png", { type: "image/png" })]);
  await flush();
  await chat.press("Enter");
  assert.equal(chat.saved.length, 0, "the edit does not go without the failed file");
  assert.equal(uploads, 1, "only the added file uploads");
  assert.match(notes.join(), /Remove/);
  const remove = [...chat.form()!.querySelectorAll("button")].find((b) =>
    /remove.*fresh/i.test(b.getAttribute("aria-label") ?? ""),
  )!;
  await React.act(async () => remove.click());
  await chat.press("Enter");
  assert.deepEqual(
    chat.saved[0]!.options.media!.map((m) => m.id),
    ["old", "doc"],
  );
  uploadsFail = false;
  await chat.unmount();
});

void test("Up and Down recall sent messages in an edit, and the chat's draft stays", async () => {
  const chat = await mountChat({ content: "old words" });
  await chat.type("new words");
  await chat.press("ArrowUp");
  assert.equal(chat.text(), "later");
  await chat.press("ArrowUp");
  assert.equal(chat.text(), "old words");
  await chat.press("ArrowDown");
  await chat.press("ArrowDown");
  assert.equal(chat.text(), "new words");
  assert.equal(chat.mainDraft(), "half written");
  await chat.unmount();
});

void test("a file sent before card ids keeps its stored original", async () => {
  const content = 'read\n\n<attached_file name="old.pdf">\ntext\n</attached_file>';
  const chat = await mountChat({
    content,
    media: [{ id: "doc", name: "old.pdf", kind: "document", url: "/d" }],
  });
  await chat.press("Enter");
  const { options, content: sent } = chat.saved[0]!;
  assert.equal(options.media!.length, 1);
  assert.equal(options.media![0]!.id, "doc");
  assert.equal(options.media![0]!.card, splitPastes(sent).files[0]!.id);
  await chat.unmount();
});

void test("Cancel and Escape change nothing, and the chat's draft stays", async () => {
  for (const close of ["Cancel", "Escape"]) {
    const chat = await mountChat({ content: "old words", media: [image("old")] });
    await chat.type("new words");
    if (close === "Escape") await chat.press("Escape");
    else await React.act(async () => chat.button("Cancel")!.click());
    assert.equal(chat.form(), null);
    assert.equal(chat.saved.length, 0);
    assert.match(chat.container.textContent!, /old words/);
    assert.equal(chat.mainDraft(), "half written");
    assert.equal(uploads, 0, "an opened edit stores no copy");
    assert.deepEqual(deleted, []);
    await chat.unmount();
  }
});

void test("an edit that closes unsaved deletes the files it uploaded, and only those", async () => {
  for (const close of ["Cancel", "Escape", "chat switch", "unmount"]) {
    for (const late of [false, true]) {
      const card = attachedFile("report.pdf", "path: attachments/doc/report.pdf\nPDF text");
      const chat = await mountChat({
        content: joinPastes({ text: "look", files: [card], pastes: [] }),
        media: [
          image("old"),
          { id: "doc", name: "report.pdf", kind: "document", url: "", card: card.id },
        ],
      });
      let end = () => {};
      if (late) uploadsWait = new Promise((resolve) => (end = resolve));
      await chat.paste([new File([new Uint8Array(3)], "fresh.png", { type: "image/png" })]);
      await chat.paste([new File(["words"], "notes.txt", { type: "text/plain" })]);
      await flush();
      assert.equal(uploads, 2, "the image and the text file's original upload");
      assert.equal(deleted.length, 0);
      if (close === "Cancel") await React.act(async () => chat.button("Cancel")!.click());
      else if (close === "Escape") await chat.press("Escape");
      else if (close === "chat switch") await chat.render({ chat: "two", busy: false });
      else await chat.unmount();
      end();
      uploadsWait = null;
      await flush();
      assert.deepEqual(
        deleted.map((url) => url.split("/").pop()).sort(),
        ["new-1", "new-2"],
        `${close}, ${late ? "upload still runs" : "upload ended"}`,
      );
      if (close !== "unmount") await chat.unmount();
      assert.equal(deleted.length, 2);
    }
  }
});

void test("a saved edit deletes no file, also after the chat closes", async () => {
  const chat = await mountChat({ content: "look", media: [image("old")] });
  await chat.paste([new File([new Uint8Array(3)], "fresh.png", { type: "image/png" })]);
  await chat.paste([new File(["words"], "notes.txt", { type: "text/plain" })]);
  await flush();
  chat.refuse(true);
  await chat.press("Enter");
  assert.deepEqual(deleted, [], "a refused Save keeps the draft's files");
  chat.refuse(false);
  await chat.press("Enter");
  assert.equal(chat.form(), null);
  assert.deepEqual(
    chat.saved[0]!.options.media!.map((m) => m.id),
    ["old", "new-1", "new-2"],
  );
  await flush();
  await chat.unmount();
  await flush();
  assert.deepEqual(deleted, []);
});

/** An edit with a pasted dataset, and a wizard that records what the edit writes. */
async function mountDatasetEdit() {
  const writes: string[] = [];
  const handed: unknown[] = [];
  const onHanded = (e: Event) => handed.push((e as CustomEvent).detail);
  dom.window.sessionStorage.removeItem("wizard:staged-dataset");
  dom.window.addEventListener("wizard:dataset-staged", onHanded as never);
  const chat = await mountChat(
    { content: "use it" },
    {
      claimsFile: (file: File) => file.name.endsWith(".csv"),
      wizard: {
        setField: (key: string) => writes.push(`set ${key}`),
        clearField: (key: string) => writes.push(`clear ${key}`),
      } as never,
    },
  );
  await chat.paste([new File(["q,a\n1,2\n"], "rows.csv", { type: "text/csv" })]);
  for (let i = 0; i < 50 && !/rows\.csv/.test(chat.form()!.textContent!); i++) await flush();
  await flush();
  assert.match(chat.form()!.textContent!, /rows\.csv/, "the dataset's card shows");
  const unmount = async () => {
    dom.window.removeEventListener("wizard:dataset-staged", onHanded as never);
    dom.window.sessionStorage.removeItem("wizard:staged-dataset");
    await chat.unmount();
  };
  return { ...chat, writes, handed, unmount };
}

const stagedOverride = {
  staged_dataset_id: "staged",
  source_dataset_id: undefined,
  dataset_ready: true,
  dataset_columns: ["q", "a"],
  // The wizard still holds an earlier file's roles when the turn starts.
  input_fields: undefined,
  expected_field: undefined,
  columns_configured: undefined,
};

void test("an accepted Save applies the edit's dataset once", async () => {
  const chat = await mountDatasetEdit();
  try {
    assert.equal(chat.writes.length, 0, "the wizard changes only on Save");
    await chat.press("Enter");
    await flush();
    assert.equal(chat.saved.length, 1);
    assert.deepEqual(chat.saved[0]!.options.override, stagedOverride);
    assert.equal(chat.writes.filter((w) => w === "set staged_dataset_id").length, 1);
    assert.equal(chat.handed.length, 1);
    assert.equal(chat.form(), null);
  } finally {
    await chat.unmount();
  }
});

void test("a Save that the send itself refuses, as after a model change, keeps the dataset for the next Save", async () => {
  const chat = await mountDatasetEdit();
  try {
    chat.refuse(true);
    await chat.press("Enter");
    await flush();
    assert.equal(chat.saved.length, 0);
    assert.deepEqual(chat.writes, []);
    chat.refuse(false);
    await chat.press("Enter");
    await flush();
    assert.equal(chat.saved.length, 1);
    assert.deepEqual(chat.saved[0]!.options.override, stagedOverride);
    assert.equal(chat.writes.filter((w) => w === "set staged_dataset_id").length, 1);
    assert.equal(chat.handed.length, 1);
  } finally {
    await chat.unmount();
  }
});

void test("Cancel after a refused Save leaves the wizard as it was", async () => {
  const chat = await mountDatasetEdit();
  try {
    chat.refuse(true);
    await chat.press("Enter");
    await flush();
    await React.act(async () => chat.button("Cancel")!.click());
    assert.equal(chat.form(), null);
    assert.deepEqual(chat.writes, []);
    assert.equal(chat.handed.length, 0);
    assert.equal(dom.window.sessionStorage.getItem("wizard:staged-dataset"), null);
  } finally {
    await chat.unmount();
  }
});

void test("a running turn holds the edit open, and a refused edit keeps its text", async () => {
  const chat = await mountChat({ content: "old words" });
  await chat.type("new words");
  await chat.render({ chat: "one", busy: true });
  await chat.press("Enter");
  assert.equal(chat.saved.length, 0);
  assert.match(notes.join(), /Wait for the reply to finish/);
  await chat.render({ chat: "one", busy: false });
  chat.refuse(true);
  await chat.press("Enter");
  assert.equal(chat.text(), "new words");
  chat.refuse(false);
  await chat.press("Enter");
  assert.equal(chat.saved[0]!.content, "new words");
  await chat.unmount();
});

void test("another chat ends the edit, and no id is on the page twice", async () => {
  const chat = await mountChat({ content: "old words" });
  await chat.type("/");
  const ids = [...chat.container.querySelectorAll("[id]")].map((e) => e.id);
  assert.equal(new Set(ids).size, ids.length);
  assert.equal(chat.container.querySelectorAll("[data-main] .bui-menu").length, 0);
  await chat.render({ chat: "two", busy: false });
  assert.equal(chat.form(), null);
  assert.equal(chat.saved.length, 0);
  assert.equal(chat.mainDraft(), "half written");
  await chat.unmount();
});
