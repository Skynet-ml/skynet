/*
 * Mounts a chat with its composer and edits a sent message in jsdom.
 * EditMessageComposer.render.test.ts runs this file through jiti inside
 * `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { TextSelection } from "prosemirror-state";
import type { EditorView } from "prosemirror-view";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { joinLineComments } from "@/shared/ui/agent/line-comments";
import { attachedFile, joinPastes, splitPastes } from "@/shared/ui/agent/pasted-text";
import { parseMarkdown, serializeMarkdown } from "@/shared/ui/agent/rich-markdown/markdown";
import type { SlashCommand } from "@/shared/ui/agent/slash-commands";
import type { AgentMessage, ModelTag } from "@/shared/ui/agent/types";
import type { EditOptions } from "../hooks/use-generalist-agent";
import { asWritten, type ModelParts } from "@/shared/ui/agent/model-parts";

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
  DOMRect: dom.window.DOMRect,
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
const { useDraftTags } = await import("../hooks/use-draft-tags");
const { forkSlice } = await import("../lib/fork");

after(() => dom.window.close());

// A test that fails leaves its chat in the page; the child then hangs and shows no message.
const open = new Set<() => Promise<void>>();
afterEach(async () => {
  uploadsFail = false;
  uploadsWait = null;
  for (const unmount of open) await unmount();
});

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
  {
    value: "codex-cli/gpt",
    label: "GPT · Codex",
    name: "GPT",
    source: "Codex",
    efforts: ["low", "medium", "high"],
    defaultEffort: "medium",
  },
  { value: "claude-cli/opus", label: "Opus · Claude", name: "Opus", source: "Claude" },
] as unknown as NonNullable<React.ComponentProps<typeof Composer>["models"]>;
/** The same model name on another host. */
const otherGpt = {
  ...models[0]!,
  value: "cursor-cli/gpt",
  label: "GPT · Cursor",
  source: "Cursor",
};
const GPT_HIGH = "@GPT\u00a0High";
const gptHigh = { value: "codex-cli/gpt", label: "GPT · Codex", effort: "high" };
/** The tag's record in "ask @GPT High". */
const askedGpt: ModelTag = { ...gptHigh, at: [[4, 13]] };
/** Each saved tag as its host, its effort and the text at its places. */
const savedTags = ({ content, options }: Saved) =>
  options.modelTags?.map(({ value, effort, at }) => [
    value,
    effort,
    ...at!.map(([start, end]) => content.slice(start, end)),
  ]);

interface Saved {
  index: number;
  content: string;
  modelParts: ModelParts;
  options: EditOptions & Pick<AgentMessage, "modelTags">;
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
  let mainTags: readonly ModelTag[] = [];
  let refuse = false;
  let fork = () => {};
  const messages = [
    { role: "user", content: "", ...message },
    { role: "user", content: "later" },
  ] as AgentMessage[];
  const suggest = { messages };
  function Chat({ chat, busy }: { chat: string; busy: boolean }) {
    const [draft, setDraft] = React.useState("half written");
    const { modelTags, modelParts, setModelTags } = useDraftTags(draft);
    React.useEffect(() => {
      mainDraft = draft;
      mainTags = modelTags;
    }, [draft, modelTags]);
    // As `useFork` fills the chat's composer from the first message.
    fork = () => {
      const slice = forkSlice(messages, 0)!;
      setDraft(slice.draft);
      setModelTags(slice.draft, slice.modelTags, slice.modelParts);
    };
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
                const { text, modelParts } = asWritten(content);
                saved.push({ index, content: text, modelParts, options });
              }}
              onClose={close}
              busy={busy}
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
            modelTags={modelTags}
            modelParts={modelParts}
            onChange={(text, tags, parts) => {
              setDraft(text);
              setModelTags(text, tags, parts);
            }}
            onSubmit={() => assert.fail("the chat's composer must not send")}
            onStop={() => {}}
            streaming={false}
            skills={skills}
            models={models}
            suggest={suggest}
          />
        </div>
      </>
    );
  }
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const unmount = async () => {
    open.delete(unmount);
    await React.act(async () => root.unmount());
    container.remove();
  };
  open.add(unmount);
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
    mainTags: () => mainTags,
    fork: () => React.act(async () => fork()),
    text: () => serializeMarkdown(editor().pmView.state.doc),
    button: (label: string) =>
      [...form()!.querySelectorAll("button")].find(
        (b) => b.textContent === label || b.getAttribute("aria-label") === label,
      ),
    /** The text of the model chips in the edit, or in another part of the chat. */
    chips: (within: Element = form()!) =>
      [...within.querySelectorAll("[data-skill-at^='model-']:not([data-model-icon])")]
        .map((e) => e.textContent)
        .join(""),
    options: () => [...form()!.querySelectorAll('[role="option"]')],
    press: (key: string, init: KeyboardEventInit = {}) =>
      React.act(async () => {
        editor().dispatchEvent(
          new dom.window.KeyboardEvent("keydown", {
            key,
            bubbles: true,
            cancelable: true,
            ...init,
          }),
        );
      }),
    /** Puts the caret before `text`, or at the end without it. */
    caret: (text?: string) =>
      React.act(async () => {
        const { state, dispatch } = editor().pmView;
        const at = text === undefined ? -1 : state.doc.textContent.indexOf(text) + 1;
        const { doc } = state;
        dispatch.call(
          editor().pmView,
          state.tr.setSelection(at < 0 ? TextSelection.atEnd(doc) : TextSelection.create(doc, at)),
        );
      }),
    /** Types at the caret as a keyboard does. */
    keys: (text: string) =>
      React.act(async () => {
        const view = editor().pmView;
        for (const char of text) {
          const { from, to } = view.state.selection;
          const insert = () => view.state.tr.insertText(char, from, to);
          if (!view.someProp("handleTextInput", (f) => f(view, from, to, char, insert)))
            view.dispatch(insert());
        }
      }),
    /** Replaces the text in one program edit, so its names tag nothing. */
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
    unmount,
  };
}

const flush = () => React.act(() => new Promise<void>((resolve) => setTimeout(resolve, 30)));
const image = (id: string) => ({ id, name: `${id}.png`, kind: "image" as const, url: "/i" });

void test("an edit opens with the skill, tag, files and comments of the message, and sends them all", async () => {
  const card = attachedFile("my report.pdf", "path: attachments/doc/report.pdf\nPDF text");
  const typed = joinPastes({ text: `$review the change ${GPT_HIGH}`, files: [card], pastes: [] });
  const chat = await mountChat({
    content: joinLineComments(typed, [{ path: "a.ts", line: 3, text: "why?" }]),
    media: [
      image("old"),
      { id: "doc", name: "my report.pdf", kind: "document", url: "/d", card: card.id },
    ],
    modelTags: [{ ...gptHigh, at: [[19, 28]] }],
  });
  assert.match(chat.text(), /\$review the change/, "the blocks are cards, not text");
  assert.doesNotMatch(chat.text(), /attached_file|line_comment/);
  assert.match(chat.chips(), /GPT.*High/s);
  assert.match(chat.form()!.textContent!, /report\.pdf/);
  assert.match(chat.form()!.textContent!, /why\?/);
  assert.ok(chat.form()!.querySelector("[data-controls]"), "mode and model controls show");
  await chat.press("Enter");
  assert.equal(chat.saved.length, 1);
  const { index, content, options } = chat.saved[0]!;
  assert.equal(index, 0);
  assert.match(content, /\$review the change/);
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
  assert.deepEqual(options.modelTags, [{ ...gptHigh, at: [[19, 28]] }]);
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
  assert.match(chat.chips(), /Opus/);
  await chat.press("Enter");
  assert.match(chat.saved[0]!.content, /^\$deploy it/);
  assert.deepEqual(savedTags(chat.saved[0]!), [["claude-cli/opus", undefined, "@Opus"]]);
  await chat.unmount();
});

void test("an edit opens with each stored tag as a chip, and its place moves with the text", async () => {
  // The message's host left the list, and another host has the same name now.
  const chat = await mountChat(
    { content: `ask ${GPT_HIGH}`, modelTags: [askedGpt] },
    { models: [otherGpt] },
  );
  assert.match(chat.chips(), /GPT.*High/s);
  await chat.caret("ask");
  await chat.keys("please ");
  await chat.caret();
  await chat.keys(" now");
  await chat.press("Enter");
  assert.equal(chat.saved[0]!.content, `please ask ${GPT_HIGH} now`);
  assert.deepEqual(chat.saved[0]!.options.modelTags, [{ ...gptHigh, at: [[11, 20]] }]);
  await chat.unmount();
});

// Each text is as the composer writes it, so an edit sends it back unchanged.
const formatted: Record<string, string> = {
  "bold beside the tag": `**ask** ${GPT_HIGH} **to check** @src/__init__.py`,
  "bold over the tag": `**ask ${GPT_HIGH} now** and read @src/app.ts`,
  "code, a link and a mention with a star": `run \`a*b\` ${GPT_HIGH} with @src/a*b.ts and [docs](https://a.test/x_y)`,
  "a list and a strike": `- first *thing*\n- ~~old~~ ${GPT_HIGH} reads @src/__init__.py`,
};
for (const [kind, content] of Object.entries(formatted)) {
  void test(`an edit keeps ${kind} through two edits`, async () => {
    const at = content.indexOf(GPT_HIGH);
    let message: Partial<AgentMessage> = {
      content,
      modelTags: [{ ...gptHigh, at: [[at, at + GPT_HIGH.length]] }],
    };
    for (const typed of ["", " again"]) {
      const chat = await mountChat(message);
      assert.match(chat.chips(), /GPT.*High/s);
      if (typed) {
        await chat.caret();
        await chat.keys(typed);
      }
      // Enter makes a list item in a list and picks a file in an open menu, so the button sends.
      await React.act(async () =>
        chat.form()!.querySelector<HTMLElement>('button[type="submit"]')!.click(),
      );
      const { content: sent, options } = chat.saved[0]!;
      if (typed) assert.match(sent, / again/);
      assert.equal(sent.replace(typed, ""), content);
      assert.deepEqual(options.modelTags, message.modelTags);
      message = { content: sent, modelTags: options.modelTags };
      await chat.unmount();
    }
  });
}

void test("an edit of a message with no tag keeps the path of a mention", async () => {
  // Each row: the message, and the text of the box when it writes the format in another way.
  for (const [content, written = content] of [
    ["read @src/__init__.py"],
    ["read @lib/_x_/y.ts"],
    ["__see @src/_components__ ok", String.raw`\_\_see @src/_components__ ok`],
    ["_see @src/foo_ ok", String.raw`\_see @src/foo_ ok`],
    ["*see @src/foo_* ok"],
    ["_see @src/foo_/_bar.py now_ ok", "*see @src/foo_/_bar.py now* ok"],
  ]) {
    const chat = await mountChat({ content });
    assert.equal(chat.text(), written);
    await chat.caret();
    await chat.keys(" now");
    await React.act(async () =>
      chat.form()!.querySelector<HTMLElement>('button[type="submit"]')!.click(),
    );
    assert.equal(chat.saved[0]!.content, `${written} now`);
    await chat.unmount();
  }
});

void test("a message from an older version, with no places for its tags, opens as plain text and sends", async () => {
  for (const content of [`ask ${GPT_HIGH}`, "ask"]) {
    const chat = await mountChat({ content, modelTags: [gptHigh] });
    assert.equal(chat.text(), content);
    assert.equal(chat.chips(), "");
    await chat.caret();
    await chat.keys(" now");
    await chat.press("Enter");
    assert.equal(chat.saved[0]!.content, `${content} now`);
    assert.equal(chat.saved[0]!.options.modelTags, undefined);
    assert.deepEqual(notes, []);
    await chat.unmount();
  }
});

const slider = (root: ParentNode) => root.querySelector<HTMLElement>('[role="slider"]');
/** The level that the effort slider shows, or null when the slider is closed. */
const shownLevel = (root: ParentNode) => slider(root)?.getAttribute("aria-valuetext") ?? null;
/** Press and release the slider at its lowest level. */
async function pickLowest(root: ParentNode) {
  const track = slider(root)!;
  track.setPointerCapture = () => {};
  track.getBoundingClientRect = () => ({ left: 0, right: 214, width: 214 }) as DOMRect;
  for (const type of ["pointerdown", "pointerup"])
    await React.act(async () => {
      track.dispatchEvent(new dom.window.MouseEvent(type, { bubbles: true, clientX: 7 }));
    });
}

void test("@ tags a model in two steps in an edit, and a click or Alt+Down changes the effort", async () => {
  const chat = await mountChat({ content: "old words" });
  const selected = () => shownLevel(chat.form()!);
  await chat.type("ask @GP");
  await chat.press("Enter");
  assert.match(selected()!, /Medium/, "the effort step opens on the default");
  await chat.press("ArrowUp");
  await chat.press("Enter");
  assert.match(chat.text(), /ask @GPT\u00a0High/);
  assert.equal(selected(), null);

  await React.act(async () =>
    chat.form()!.querySelector<HTMLElement>("[data-skill-at='model-0']")!.click(),
  );
  assert.match(selected()!, /High/, "a click opens the chip's own effort");
  await pickLowest(chat.form()!);
  assert.match(chat.text(), /@GPT\u00a0Low/);

  await React.act(async () => {
    const view = chat.editor().pmView;
    view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, 8)));
  });
  await chat.press("ArrowDown", { altKey: true });
  assert.match(selected()!, /Low/);
  await chat.press("ArrowUp");
  await chat.press("Enter");
  assert.match(chat.text(), /@GPT\u00a0Medium/);
  assert.equal(chat.saved.length, 0);
  await chat.press("Enter");
  assert.deepEqual(savedTags(chat.saved[0]!), [["codex-cli/gpt", "medium", "@GPT\u00a0Medium"]]);
  await chat.unmount();
});

void test("an edit changes the effort of a stored tag, adds a tag, and sends both", async () => {
  const chat = await mountChat({
    content: `ask ${GPT_HIGH}`,
    modelTags: [askedGpt],
    media: [image("old")],
  });
  await React.act(async () =>
    chat.form()!.querySelector<HTMLElement>("[data-skill-at='model-0']")!.click(),
  );
  await pickLowest(chat.form()!);
  await chat.caret();
  await chat.keys(" and @Opus now");
  await chat.press("Enter");
  assert.deepEqual(savedTags(chat.saved[0]!), [
    ["codex-cli/gpt", "low", "@GPT\u00a0Low"],
    ["claude-cli/opus", undefined, "@Opus"],
  ]);
  assert.deepEqual(
    chat.saved[0]!.options.media!.map((m) => m.id),
    ["old"],
  );
  await chat.unmount();
});

void test("a deleted tag is not sent, and Undo brings it back on its own host", async () => {
  for (const undone of [false, true]) {
    const chat = await mountChat(
      { content: `ask ${GPT_HIGH} now`, modelTags: [askedGpt] },
      { models: [otherGpt] },
    );
    await React.act(async () => {
      const view = chat.editor().pmView;
      view.dispatch(view.state.tr.delete(5, 15));
    });
    assert.equal(chat.text(), "ask now");
    assert.equal(chat.chips(), "");
    if (undone) {
      await chat.press("z", { ctrlKey: true });
      assert.match(chat.chips(), /GPT.*High/s);
    }
    await chat.press("Enter");
    assert.equal(chat.saved[0]!.content, undone ? `ask ${GPT_HIGH} now` : "ask now");
    assert.deepEqual(chat.saved[0]!.options.modelTags, undone ? [askedGpt] : undefined);
    await chat.unmount();
  }
});

void test("the message that comes back after a command has its own tags, also after a file was removed", async () => {
  const chat = await mountChat(
    {
      content: joinPastes({
        text: `ask ${GPT_HIGH} now`,
        files: [attachedFile("a.txt", "words")],
        pastes: [],
      }),
      modelTags: [askedGpt],
    },
    { models: [otherGpt] },
  );
  const remove = [...chat.form()!.querySelectorAll("button")].find((b) =>
    /remove/i.test(b.getAttribute("aria-label") ?? ""),
  )!;
  await React.act(async () => remove.click());
  assert.match(chat.chips(), /GPT.*High/s, "the tag stays when a file goes");
  await chat.type("/settings");
  await chat.press("Enter");
  assert.deepEqual(chat.ran, ["settings:"]);
  assert.match(chat.chips(), /GPT.*High/s);
  await chat.press("Enter");
  assert.equal(chat.saved[0]!.content, `ask ${GPT_HIGH} now`);
  assert.deepEqual(chat.saved[0]!.options.modelTags, [askedGpt]);
  await chat.unmount();
});

void test("text before a tag that Send trims moves its place", async () => {
  const chat = await mountChat({ content: `ask ${GPT_HIGH} now`, modelTags: [askedGpt] });
  await chat.caret("ask");
  await chat.keys("  ");
  await chat.press("Enter");
  assert.deepEqual(savedTags(chat.saved[0]!), [["codex-cli/gpt", "high", GPT_HIGH]]);
  await chat.unmount();
});

// A draft with a card loses the space before its typed text, so a tag's place must move with it.
const comment = { path: "a.ts", line: 3, text: "why?" };
const withCards: Record<string, (text: string) => string> = {
  "a file card": (text) =>
    joinPastes({ text, files: [attachedFile("a.txt", "path: x/a.txt\nor @GPT")], pastes: [] }),
  "a paste card": (text) => joinPastes({ text, files: [], pastes: [`or ${GPT_HIGH}`] }),
  "a line comment": (text) => joinLineComments(text, [comment]),
  "a card and a line comment": (text) =>
    joinLineComments(joinPastes({ text, files: [], pastes: ["words"] }), [comment]),
};
for (const [kind, build] of Object.entries(withCards)) {
  const spaced = (space: string) => ({
    content: build(`${space}ask ${GPT_HIGH} now`),
    modelTags: [{ ...gptHigh, at: [[space.length + 4, space.length + 13]] }] as ModelTag[],
  });
  const right = [["codex-cli/gpt", "high", GPT_HIGH]];
  void test(`space typed before a tag keeps its place in an edit with ${kind}`, async () => {
    const chat = await mountChat(spaced(""));
    try {
      await chat.caret("ask");
      await chat.keys("  ");
      assert.match(chat.chips(), /GPT.*High/s);
      await chat.press("Enter");
      assert.match(chat.saved[0]!.content, /^ask @GPT/);
      assert.deepEqual(savedTags(chat.saved[0]!), right);
    } finally {
      await chat.unmount();
    }
  });
  for (const space of ["  ", "\n\n "]) {
    const title = `${JSON.stringify(space)} first and ${kind}`;
    void test(`a message with ${title} keeps its tag in an edit, also after Up and Down`, async () => {
      const chat = await mountChat(spaced(space));
      try {
        assert.match(chat.chips(), /GPT.*High/s);
        await chat.caret();
        await chat.keys(" ok");
        await chat.press("ArrowUp");
        assert.equal(chat.text(), "later");
        await chat.press("ArrowUp");
        assert.match(chat.chips(), /GPT.*High/s, "the recalled message has its tag");
        await chat.press("ArrowDown");
        await chat.press("ArrowDown");
        assert.match(chat.chips(), /GPT.*High/s, "the edit's own draft has its tag");
        await chat.press("Enter");
        assert.match(chat.saved[0]!.content, /^ask @GPT.High now ok/);
        assert.deepEqual(savedTags(chat.saved[0]!), right);
      } finally {
        await chat.unmount();
      }
    });
    void test(`a fork of a message with ${title} shows its tag`, async () => {
      const chat = await mountChat(spaced(space));
      try {
        await chat.fork();
        assert.match(chat.chips(chat.container.querySelector("[data-main]")!), /GPT.*High/s);
        assert.deepEqual(
          chat.mainTags().flatMap((t) => t.at!.map(([a, b]) => chat.mainDraft().slice(a, b))),
          [GPT_HIGH],
        );
      } finally {
        await chat.unmount();
      }
    });
  }
}

void test("a command in an edit brings back a message with space first, a line comment and its tag", async () => {
  const chat = await mountChat({
    content: joinLineComments(`  ask ${GPT_HIGH} now`, [comment]),
    modelTags: [{ ...gptHigh, at: [[6, 15]] }],
  });
  try {
    await chat.type("/settings");
    await chat.press("Enter");
    assert.deepEqual(chat.ran, ["settings:"]);
    assert.match(chat.chips(), /GPT.*High/s);
    await chat.press("Enter");
    assert.deepEqual(savedTags(chat.saved[0]!), [["codex-cli/gpt", "high", GPT_HIGH]]);
  } finally {
    await chat.unmount();
  }
});

void test("Up in an edit brings an earlier message back with its tags, and Down the edit's own", async () => {
  const chat = await mountChat({ content: `ask ${GPT_HIGH} now`, modelTags: [askedGpt] });
  await chat.caret();
  await chat.keys(" or @Opus please");
  await chat.press("ArrowUp");
  assert.equal(chat.text(), "later");
  assert.equal(chat.chips(), "");
  await chat.press("ArrowUp");
  assert.match(chat.chips(), /GPT.*High/s);
  assert.doesNotMatch(chat.chips(), /Opus/);
  await chat.press("ArrowDown");
  await chat.press("ArrowDown");
  assert.match(chat.chips(), /GPT.*High.*Opus/s);
  assert.equal(chat.mainDraft(), "half written");
  assert.deepEqual(chat.mainTags(), []);
  await chat.unmount();
});

void test("Cancel keeps the tags of the message", async () => {
  const message = { content: `ask ${GPT_HIGH} now`, modelTags: [askedGpt] };
  const chat = await mountChat(message);
  await chat.caret();
  await chat.keys(" and @Opus too");
  assert.match(chat.chips(), /Opus/);
  await React.act(async () => chat.button("Cancel")!.click());
  assert.equal(chat.form(), null);
  assert.equal(chat.saved.length, 0);
  assert.deepEqual(message.modelTags, [askedGpt]);
  assert.equal(chat.mainDraft(), "half written");
  const edit = chat.container.querySelector<HTMLElement>('[aria-label="Edit and resend"]')!;
  await React.act(async () => edit.click());
  await flush();
  assert.match(chat.chips(), /GPT.*High/s);
  assert.doesNotMatch(chat.chips(), /Opus/);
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

/** The list of a chat with a CLI: `/compact` is a command of both, `/clear` is this app's `/new`. */
const cliList: SlashCommand[] = [
  ...commands,
  { name: "compact", description: "Compact", claimed: true },
  { name: "clear", description: "New chat", cli: "Claude Code", as: "new" },
  { name: "plan", description: "Plan", cli: "Claude Code", as: "plan", prefix: true },
  { name: "sandbox", description: "", cli: "Claude Code", hidden: true, notice: "Only a terminal." },
  { name: "compact", description: "Claude's", cli: "Claude Code", send: true },
];

void test("an edit knows the CLI's commands: none that this app runs or refuses goes as text", async () => {
  const chat = await mountChat({ content: "old words" }, { commands: cliList });
  for (const [typed, note] of [
    ["/clear", /\/clear/],
    ["/plan add a test", /\/plan/],
    ["/compact now", /\/compact/],
    ["/sandbox", /Only a terminal/],
  ] as const) {
    notes.length = 0;
    await chat.type(typed);
    await chat.press("Enter");
    assert.match(notes.join(), note);
  }
  assert.deepEqual([chat.saved.length, chat.ran], [0, []]);
  await chat.unmount();
});

void test("a sent CLI command is edited and sent again as a command", async () => {
  const chat = await mountChat({ content: "/compact keep the API" }, { commands: cliList });
  await chat.type("/compact keep the tests");
  await chat.press("Enter");
  assert.equal(chat.saved.length, 1);
  assert.match(JSON.stringify(chat.saved[0]), /\/compact keep the tests/);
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
async function mountDatasetEdit(over: Parameters<typeof mountChat>[1] = {}) {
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
      ...over,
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

// Only the chat's own composer waits for a /compact; an edit cancels it.
for (const compacting of [false, true]) {
  const when = compacting ? "during a /compact" : "with no /compact";
  // The edit has no such prop, so this fails if it takes one again.
  const over = { compacting } as Parameters<typeof mountChat>[1];
  const kinds: Record<string, Partial<AgentMessage>> = {
    text: { content: "look" },
    image: { content: "look", media: [image("old")] },
    tag: { content: `ask ${GPT_HIGH}`, modelTags: [askedGpt] },
  };
  for (const [kind, message] of Object.entries(kinds)) {
    void test(`an edit with ${kind} goes once ${when}`, async () => {
      const chat = await mountChat(message, over);
      try {
        await chat.caret();
        await chat.keys(" again");
        await chat.press("Enter");
        assert.deepEqual(notes, []);
        assert.equal(chat.saved.length, 1);
        assert.equal(chat.saved[0]!.content, `${message.content} again`);
        assert.deepEqual(
          chat.saved[0]!.options.media?.map((m) => m.id),
          message.media?.map((m) => m.id),
        );
        assert.deepEqual(chat.saved[0]!.options.modelTags, message.modelTags);
        assert.equal(chat.form(), null);
      } finally {
        await chat.unmount();
      }
    });
  }
  void test(`an edit with a dataset goes once ${when}`, async () => {
    const chat = await mountDatasetEdit(over);
    try {
      await chat.press("Enter");
      await flush();
      assert.equal(chat.saved.length, 1);
      assert.deepEqual(chat.saved[0]!.options.override, stagedOverride);
      assert.equal(chat.handed.length, 1);
    } finally {
      await chat.unmount();
    }
  });
}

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
