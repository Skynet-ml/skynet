/*
 * Mounts useComposerDrafts with the real composer in jsdom, as the chat panel does.
 * use-composer-drafts.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { after, test } from "node:test";
import { setFlagsFromString } from "node:v8";
import { runInNewContext } from "node:vm";
import * as React from "react";
import { JSDOM } from "jsdom";
import { undo } from "prosemirror-history";
import { TextSelection } from "prosemirror-state";
import type { EditorView } from "prosemirror-view";
import ts from "typescript";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ModelTag } from "@/shared/ui/agent/types";
import type { DraftView } from "../lib/composer-drafts";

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
// The provider icons need these when they load.
Object.assign(globalThis, { matchMedia: dom.window.matchMedia, customElements: dom.window.customElements });
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
// ProseMirror measures the caret; jsdom has no layout, so every box is empty.
const emptyRect = () => ({ x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 });
for (const proto of [dom.window.Range.prototype, dom.window.Element.prototype] as never[]) {
  Object.assign(proto, { getClientRects: () => [], getBoundingClientRect: emptyRect });
}
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { Composer } = await import("@/shared/ui/agent/composer");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { UserPrefsProvider } = await import("@/features/settings/hooks/use-user-prefs");
const { clearAllDrafts } = await import("@/shared/lib/composer-draft-storage");
const { forgetChatDraft } = await import("../lib/composer-drafts");
const { useComposerDrafts } = await import("./use-composer-drafts");
const { putDatasetChip } = await import("../lib/dataset-chip");
const { attachedFile, joinPastes } = await import("@/shared/ui/agent/pasted-text");
const { schema, tagMark } = await import("@/shared/ui/agent/rich-markdown/markdown");

after(() => dom.window.close());

const chat = (id: string | null): DraftView => ({
  owner: "ann",
  conversationId: id,
  sessionKey: id ?? "new",
  blank: id === null,
  setup: false,
});

type Extra = Partial<React.ComponentProps<typeof Composer>>;

async function mountPanel(
  first: DraftView,
  extra: Extra = {},
  keepStorage = false,
  Mode: typeof React.StrictMode = React.Fragment,
) {
  if (!keepStorage) window.localStorage.clear();
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const dropped: string[] = [];
  let drafts!: ReturnType<typeof useComposerDrafts>;
  function Panel({ view }: { view: DraftView }) {
    drafts = useComposerDrafts(view, (id) => dropped.push(id));
    return (
      <Composer
        chatKey={drafts.draftId}
        editorDocs={drafts.editorDocs}
        pastedSecrets={drafts.pastedSecrets}
        value={drafts.draft}
        modelTags={drafts.modelTags}
        onChange={drafts.changeDraft}
        onUpdate={drafts.setDraft}
        onHold={() => drafts.holdDraft(drafts.draftId)}
        onSubmit={() => {}}
        sendAriaLabel="send"
        {...extra}
      />
    );
  }
  const show = (view: DraftView) =>
    React.act(async () =>
      root.render(
        <Mode>
          <LocaleProvider initialLocale="en">
            <UserPrefsProvider>
              <Panel view={view} />
            </UserPrefsProvider>
          </LocaleProvider>
        </Mode>,
      ),
    );
  await show(first);
  const view = () =>
    (container.querySelector(".ProseMirror") as HTMLElement & { pmView: EditorView }).pmView;
  return {
    show,
    container,
    dropped,
    view,
    drafts: () => drafts,
    type: (text: string) =>
      React.act(async () => view().dispatch(view().state.tr.insertText(text))),
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

void test("the composer shows each chat's own text, and Undo does not cross chats", async () => {
  const p = await mountPanel(chat("a"));
  await p.type("alpha");
  assert.equal(p.drafts().draft, "alpha");
  await p.show(chat("b"));
  assert.equal(p.view().state.doc.textContent, "");
  await React.act(async () => void undo(p.view().state, p.view().dispatch));
  assert.equal(p.drafts().draft, "", "Undo brings no text from the other chat");
  await p.type("beta");
  await p.show(chat("a"));
  assert.equal(p.view().state.doc.textContent, "alpha");
  await React.act(async () => void undo(p.view().state, p.view().dispatch));
  assert.equal(p.drafts().draft, "", "Undo works on this chat's own text");
  await p.show(chat("b"));
  assert.equal(p.view().state.doc.textContent, "beta");
  await p.unmount();
});

void test("a new chat keeps its editor and its text when it gets its id", async () => {
  const p = await mountPanel(chat(null));
  const editor = p.view();
  await p.show({ ...chat(null), blank: false });
  await p.type("typed during the reply");
  await React.act(async () => p.drafts().adoptChat("new", "a"));
  await p.show({ ...chat("a"), sessionKey: "new" });
  assert.equal(p.view(), editor, "the editor does not remount");
  assert.equal(p.drafts().draft, "typed during the reply");
  await p.show({ ...chat(null), sessionKey: "next" });
  assert.equal(p.drafts().draft, "");
  await p.unmount();
});

void test("a chat change in an open option picker clears only the filter of the chat before", async () => {
  const p = await mountPanel(chat("b"), {
    slash: {
      commands: [
        { name: "model", description: "Model", options: [{ value: "a/one", label: "One" }] },
      ],
      onRun: () => {},
    } as unknown as Extra["slash"],
  });
  await p.type("beta");
  await p.show(chat("a"));
  await React.act(async () => p.view().focus());
  await p.type("/model");
  await React.act(async () => {
    p.view().dom.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }),
    );
  });
  await p.type("on");
  assert.equal(p.drafts().draft, "on", "the picker filters by the draft");
  await p.show(chat("b"));
  assert.equal(p.drafts().draft, "beta");
  await p.show(chat("a"));
  assert.equal(p.drafts().draft, "");
  await p.unmount();
});

void test("a deleted chat drops its draft in the panel and in the storage", async () => {
  const p = await mountPanel(chat("a"));
  await p.type("gone soon");
  const id = p.drafts().draftId;
  await p.show(chat("b"));
  assert.equal(window.localStorage.length, 1);
  await React.act(async () => forgetChatDraft("a"));
  assert.deepEqual(p.dropped, [id]);
  assert.equal(p.drafts().hasDraft(id), false);
  assert.equal(window.localStorage.length, 0);
  await p.unmount();
});

void test("what the user types while a saved chat loads goes to that chat, in the same editor", async () => {
  const p = await mountPanel(chat(null));
  const id = p.drafts().draftId;
  const give = p.drafts().catchDraft();
  await p.type("for a");
  const editor = p.view();
  // A file that is still read counts as a part of the draft, and it finds the draft by its id.
  const release = p.drafts().holdDraft(id);
  await React.act(async () => give("a"));
  await p.show(chat("a"));
  release();
  assert.equal(p.drafts().draftId, id);
  assert.equal(p.drafts().draft, "for a");
  assert.equal(p.view(), editor);
  await p.show(chat(null));
  assert.equal(p.drafts().draft, "");
  assert.equal(window.localStorage.length, 1);
  await p.unmount();

  const again = await mountPanel(chat("a"), {}, true);
  assert.equal(again.drafts().draft, "for a");
  await again.unmount();
});

void test("the draft of a new chat stays there when the saved chat has a draft or the text is older", async () => {
  const p = await mountPanel(chat("a"));
  await p.type("own draft");
  await p.show(chat(null));
  const give = p.drafts().catchDraft();
  await p.type("typed");
  await React.act(async () => give("a"));
  assert.equal(p.drafts().draft, "typed");
  await p.show(chat("a"));
  assert.equal(p.drafts().draft, "own draft");

  await p.show(chat(null));
  const late = p.drafts().catchDraft();
  await p.type(" more");
  await React.act(async () => late("b"));
  await p.show(chat("b"));
  assert.equal(p.drafts().draft, "");
  await p.show(chat(null));
  assert.match(p.drafts().draft, /typed/);
  await p.unmount();
});

void test("a load that ends on another chat, or that fails, moves no text", async () => {
  const p = await mountPanel(chat(null));
  const give = p.drafts().catchDraft();
  await p.type("typed");
  await p.show(chat("b"));
  await React.act(async () => give("a"));
  await p.show(chat("a"));
  assert.equal(p.drafts().draft, "");
  // A failed load never calls `give`: the text is still in the new chat.
  await p.show(chat(null));
  assert.equal(p.drafts().draft, "typed");
  await p.unmount();
});

const panel = ts.createSourceFile(
  "panel.tsx",
  readFileSync("src/features/agent-panel/components/GeneralistPanel.tsx", "utf8"),
  ts.ScriptTarget.Latest,
  true,
  ts.ScriptKind.TSX,
);

/** The view that the panel gives its drafts while `loadingChat` loads over the chat of `agent`. */
function panelView(
  agent: { conversationId: string | null; sessionKey: string; messages: unknown[] },
  loadingChat: string | null,
): DraftView {
  let code = "";
  const visit = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node) && node.name.getText(panel) === "draftChat")
      code = `const draftChat = ${node.initializer!.getText(panel)};`;
    if (ts.isCallExpression(node) && node.expression.getText(panel) === "useComposerDrafts")
      code += `return ${node.arguments[0]!.getText(panel)};`;
    ts.forEachChild(node, visit);
  };
  visit(panel);
  const context = { agent, loadingChat, account: "ann", isLocalMode: () => false, setupChat: false };
  return new Function(...Object.keys(context), code)(...Object.values(context));
}

void test("text typed while a chat loads over an open one is that chat's, for each picked chat", async () => {
  const old = { conversationId: "a", sessionKey: "s1", messages: ["old"] };
  const p = await mountPanel(panelView(old, null));
  await p.type("for a");
  await p.show(panelView(old, "b"));
  assert.equal(p.drafts().draft, "");
  await p.type("for b");
  // The user picks c before b loads.
  await p.show(panelView(old, "c"));
  assert.equal(p.drafts().draft, "");
  await p.type("for c");
  const typed = p.drafts().draftId;
  await p.show(panelView({ conversationId: "c", sessionKey: "s2", messages: ["c"] }, null));
  assert.deepEqual([p.drafts().draftId, p.drafts().draft], [typed, "for c"]);

  // New chat while b loads again, then the old chat after a load that failed.
  await p.show(panelView(old, "b"));
  assert.equal(p.drafts().draft, "for b");
  await p.show(panelView({ conversationId: null, sessionKey: "s3", messages: [] }, null));
  assert.equal(p.drafts().draft, "");
  await p.show(panelView(old, null));
  assert.equal(p.drafts().draft, "for a");
  await p.unmount();
});

void test("an old chat that gets its id while another chat loads keeps its own draft", async () => {
  const old = { conversationId: null, sessionKey: "s1", messages: ["first message"] };
  const p = await mountPanel(panelView(old, null));
  await p.type("for the old chat");
  await p.show(panelView(old, "b"));
  await p.type("for b");
  await React.act(async () => p.drafts().adoptChat("s1", "a"));
  assert.equal(p.drafts().draft, "for b");
  await p.show(panelView({ ...old, conversationId: "a" }, null));
  assert.equal(p.drafts().draft, "for the old chat");
  await p.show(panelView({ conversationId: "b", sessionKey: "s2", messages: ["b"] }, null));
  assert.equal(p.drafts().draft, "for b");
  await p.unmount();
});

void test("while a saved chat loads, Send and /loop send nothing and keep the text", async () => {
  const calls: string[] = [];
  const p = await mountPanel(chat(null), {
    sendBlocked: "Loading",
    onSubmit: () => calls.push("send"),
    slash: {
      commands: [{ name: "loop", description: "", needsText: true, notice: "Loading" }],
      run: () => calls.push("loop"),
    },
  });
  const enter = () =>
    React.act(async () => {
      p.view().dom.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    });
  await p.type("hello");
  const send = p.container.querySelector('button[aria-label="send"]')!;
  assert.equal(send.getAttribute("aria-disabled"), "true");
  await enter();
  assert.equal(p.drafts().draft, "hello");
  await React.act(async () => p.drafts().setDraft("/loop check it"));
  await enter();
  assert.equal(p.drafts().draft, "/loop check it");
  assert.deepEqual(calls, []);
  await p.unmount();
});

void test("text for a chat that is not on screen goes before the draft that is there, with its tags", async () => {
  const opus = { value: "a/opus", label: "Opus" };
  const p = await mountPanel(chat(null));
  await React.act(async () =>
    p.drafts().changeDraft("@Opus half a thought", [{ ...opus, at: [[0, 5]] }], [[6, 10]]),
  );
  await p.show(chat("a"));
  await React.act(async () => {
    p.drafts().addToChat(null, {
      text: "ask @Opus now",
      modelTags: [{ ...opus, at: [[4, 9]] }],
      modelParts: [[10, 13]],
    });
  });
  assert.equal(p.drafts().draft, "");
  await p.show(chat(null));
  assert.equal(p.drafts().draft, "ask @Opus now\n\n@Opus half a thought");
  assert.deepEqual(p.drafts().modelTags, [{ ...opus, at: [[4, 9], [15, 20]] }]);
  assert.deepEqual(p.drafts().modelParts, [[10, 13], [21, 25]]);
  await p.unmount();
});

void test("text for a chat with no draft is its draft", async () => {
  const p = await mountPanel(chat("a"));
  await React.act(async () => {
    p.drafts().addToChat(null, { text: "ask now", modelTags: [], modelParts: [[0, 3]] });
  });
  await p.show(chat(null));
  assert.equal(p.drafts().draft, "ask now");
  assert.deepEqual(p.drafts().modelParts, [[0, 3]]);
  await p.unmount();
});

void test("a queued message taken back after a chat change goes to its own chat", async () => {
  let give: (text: string) => void = () => {};
  const p = await mountPanel(chat("a"), {
    streaming: true,
    midTurn: {
      steering: [],
      queued: [{ id: "q1", text: "queued words" }],
      queue: () => {},
      steer: () => {},
      remove: () => {},
      edit: () => new Promise<string>((resolve) => (give = resolve)),
    } as unknown as Extra["midTurn"],
  });
  const edit = [...p.container.querySelectorAll("button")].find((b) =>
    /edit/i.test(b.getAttribute("aria-label") ?? b.textContent ?? ""),
  );
  assert.ok(edit, "the queued message has an Edit button");
  await React.act(async () => edit.click());
  await p.show(chat("b"));
  await React.act(async () => give("queued words"));
  assert.equal(p.drafts().draft, "");
  await p.show(chat("a"));
  assert.equal(p.drafts().draft, "queued words");
  await p.unmount();
});

const stored = () =>
  Array.from({ length: window.localStorage.length }, (_, i) =>
    window.localStorage.getItem(window.localStorage.key(i)!),
  ).join();

void test("the draft of a chat that gets its id off screen is stored under that id", async () => {
  const p = await mountPanel(chat(null));
  await p.show({ ...chat(null), blank: false });
  await p.type("waits");
  await p.show(chat("b"));
  assert.equal(stored(), "", "no id, no record");
  await React.act(async () => p.drafts().adoptChat("new", "a"));
  assert.match(stored(), /waits/);
  await p.show({ ...chat("a"), sessionKey: "reopened" });
  assert.equal(p.drafts().draft, "waits");
  await p.unmount();
});

const setupChat = (sessionKey: string, id: string | null = null): DraftView => ({
  ...chat(id),
  sessionKey,
  setup: true,
});

void test("a setup that ended leaves no text for the next setup", async () => {
  const p = await mountPanel(setupChat("s1"));
  await p.type("setup one text");
  const id = p.drafts().draftId;
  await p.show(chat(null));
  await React.act(async () => p.drafts().dropSetup());
  await p.show(setupChat("s2"));
  assert.equal(p.drafts().draft, "");
  assert.deepEqual(p.dropped, [id]);
  await p.unmount();
});

void test("a setup chat that restarts with no id keeps the typed text, and its next id too", async () => {
  const p = await mountPanel(setupChat("s1", "x"));
  await p.type("typed meanwhile");
  await React.act(async () => p.drafts().restartSetup());
  await p.show(setupChat("s2"));
  assert.equal(p.drafts().draft, "typed meanwhile");
  assert.equal(stored(), "", "the gone chat has no record");
  await React.act(async () => p.drafts().adoptChat("s2", "y"));
  await p.show(setupChat("s2", "y"));
  assert.equal(p.drafts().draft, "typed meanwhile");
  await p.unmount();
});

void test("no late work writes a draft after the sign-out, and the next sign-in saves again", async () => {
  const p = await mountPanel(chat(null));
  await p.show({ ...chat(null), blank: false });
  await p.type("private");
  await p.show(chat("a"));
  await p.type("private too");
  const { draftId, patchDraftOf, setDraftOf } = p.drafts();
  await React.act(async () => clearAllDrafts());
  assert.equal(stored(), "");
  await React.act(async () => {
    patchDraftOf(draftId, (draft) => ({ ...draft, text: "late rewind" }));
    setDraftOf(draftId, "late voice text");
    p.drafts().adoptChat("new", "n");
  });
  assert.equal(p.drafts().hasDraft(draftId), false, "a late upload or read finds no draft");
  await p.type("typed while the sign-out runs");
  assert.equal(stored(), "");
  await p.show({ ...chat("a"), owner: null });
  await p.show({ ...chat("a"), owner: "bob" });
  assert.equal(p.drafts().draft, "");
  assert.equal(stored(), "");
  await React.act(async () => {
    patchDraftOf(draftId, (draft) => ({ ...draft, text: "late rewind" }));
  });
  await p.type("bob's");
  assert.match(stored(), /bob's/);
  assert.doesNotMatch(stored(), /late|private|typed/);
  await p.unmount();
});

void test("the Mac app's user keeps new drafts after an unlink, and a late rewind writes none", async () => {
  const local = (id: string) => ({ ...chat(id), owner: "local" });
  const p = await mountPanel(local("a"));
  await p.type("before");
  const { draftId, patchDraftOf } = p.drafts();
  await React.act(async () => clearAllDrafts());
  await React.act(async () => {
    patchDraftOf(draftId, (draft) => ({ ...draft, text: "late rewind" }));
  });
  assert.equal(stored(), "");
  await p.type("after");
  assert.match(stored(), /after/);
  await p.unmount();
});

const models = [{ value: "openai/one", label: "Model One" }] as unknown as Extra["models"];
const TAG: ModelTag = {
  value: "codex-cli/gpt",
  label: "GPT-6 · Codex",
  effort: "high",
  at: [[4, 15]],
};
const TAGGED = "ask @GPT-6\u00a0High";
const chips = (root: HTMLElement) =>
  [...root.querySelectorAll("[data-skill-at^='model-']:not([data-model-icon])")]
    .map((e) => e.textContent)
    .join("");
const fillTagged = (p: Awaited<ReturnType<typeof mountPanel>>, id: string) =>
  React.act(async () => {
    p.drafts().addToChat(id, { text: TAGGED, modelTags: [TAG], modelParts: [] });
  });

void test("each chat keeps its own tag records, also over a reload", async () => {
  const p = await mountPanel(chat("b"), { models });
  await fillTagged(p, "a");
  assert.deepEqual(p.drafts().modelTags, []);
  assert.equal(chips(p.container), "");
  await p.show(chat("a"));
  assert.match(chips(p.container), /GPT-6.*High/s);
  await React.act(async () => {
    const { tr } = p.view().state;
    p.view().dispatch(tr.setSelection(TextSelection.atStart(tr.doc)));
  });
  await p.type("please ");
  const moved = [{ ...TAG, at: [[11, 22]] }];
  assert.deepEqual(p.drafts().modelTags, moved, "the place moves with the text");
  await p.show(chat("b"));
  await p.type("plain");
  assert.deepEqual(p.drafts().modelTags, []);
  await p.show(chat("a"));
  assert.deepEqual(p.drafts().modelTags, moved);
  await p.unmount();

  const reloaded = await mountPanel(chat("a"), { models }, true);
  assert.equal(reloaded.drafts().draft, `please ${TAGGED}`);
  assert.deepEqual(reloaded.drafts().modelTags, moved);
  assert.match(chips(reloaded.container), /GPT-6.*High/s, "the host is not in the list, but stays");
  await reloaded.show(chat("b"));
  assert.equal(reloaded.drafts().draft, "plain");
  assert.equal(chips(reloaded.container), "");
  await reloaded.unmount();
});

const { strong, em, strike, code } = schema.marks;
const words = (text: string, ...marks: Array<typeof strong>) =>
  schema.text(text, marks.map((mark) => mark.create()));
const chip = (...marks: Array<typeof strong>) => {
  const name = TAGGED.slice(4);
  return schema.text(name, tagMark(TAG, name).addToSet(marks.map((mark) => mark.create())));
};
for (const [kind, ...content] of [
  ["a file mention", chip(), words(" reads @src/__init__.py and @src/a_b.ts")],
  // The draft writes a space at the edge of bold text outside of it, so these spaces are plain.
  ["bold beside the tag", words("ask", strong), words(" "), chip(), words(" "), words("now", strong)],
  ["bold over the tag", words("ask ", strong), chip(strong), words(" @src/__init__.py", strong)],
  ["a strike and italics", words("old", strike), words(" "), chip(em), words(" @src/a_b.ts", em)],
  ["code beside the tag", words("a*b", code), words(" "), chip(), words(" 2*3 @src/a*b.ts")],
] as const) {
  void test(`a draft with a tag and ${kind} is the same after a chat change and a reload`, async () => {
    const p = await mountPanel(chat("a"), { models });
    await React.act(async () => {
      const { tr, doc } = p.view().state;
      p.view().dispatch(
        tr.replaceWith(0, doc.content.size, schema.nodes.paragraph.create(null, [...content])),
      );
    });
    const now = (panel: typeof p) => ({
      doc: panel.view().state.doc.toJSON() as unknown,
      draft: panel.drafts().draft,
      tags: panel.drafts().modelTags,
    });
    const before = now(p);
    await p.show(chat("b"));
    await p.type("plain");
    await p.show(chat("a"));
    const back = now(p);
    await p.unmount();
    const reloaded = await mountPanel(chat("a"), { models }, true);
    const after = now(reloaded);
    await reloaded.unmount();
    assert.equal(before.tags.length, 1);
    assert.deepEqual(back, before);
    assert.deepEqual(after, before);
  });
}

const { paragraph, code_block, hard_break } = schema.nodes;
const line = (...content: Array<ReturnType<typeof words>>) => paragraph.create(null, content);
for (const [kind, ...blocks] of [
  ["four spaces at the start", line(words("    hi there"))],
  ["a tab at the start", line(words("\thi there"))],
  ["an indented line after a blank line", line(words("look:")), line(words("    hi *there*"))],
  ["an indented line after a line break", line(words("a  "), hard_break.create(), words("    b"))],
  ["a space at the end", line(words("hi "))],
  ["four spaces before a tag", line(words("    "), chip(), words(" hi"))],
  ["a tag and an indented line", line(chip()), line(words("    hi there"))],
  ["a code block", line(words("look:")), code_block.create(null, words("    a*b\n\n  c"))],
] as const) {
  void test(`a draft with ${kind} is the same after a chat change and a reload`, async () => {
    const fill = async () => {
      const p = await mountPanel(chat("a"), { models });
      await React.act(async () => {
        const { tr, doc } = p.view().state;
        tr.replaceWith(0, doc.content.size, [...blocks]);
        p.view().dispatch(tr.setSelection(TextSelection.atEnd(tr.doc)));
      });
      return p;
    };
    const now = (panel: Awaited<ReturnType<typeof fill>>) => ({
      doc: panel.view().state.doc.toJSON() as unknown,
      draft: panel.drafts().draft,
      tags: panel.drafts().modelTags,
    });
    const typed = async (panel: Awaited<ReturnType<typeof fill>>) => {
      await React.act(async () => {
        const { tr } = panel.view().state;
        panel.view().dispatch(tr.setSelection(TextSelection.atEnd(tr.doc)));
      });
      await panel.type("!");
      const { draft, tags } = now(panel);
      await panel.unmount();
      return { draft, tags };
    };
    // This panel never leaves the chat, so its text is the one to match.
    const stayed = await typed(await fill());

    const p = await fill();
    const before = now(p);
    await p.show(chat("b"));
    await p.show(chat("a"));
    assert.deepEqual(now(p), before);
    await p.unmount();
    const reloaded = await mountPanel(chat("a"), { models }, true);
    assert.deepEqual(now(reloaded), before);
    assert.deepEqual(await typed(reloaded), stayed);
  });
}

type Panel = Awaited<ReturnType<typeof mountPanel>>;
/** Types each character as a key, with the editor's own rules. A new line is Shift+Enter. */
const keys = (p: Panel, text: string) =>
  React.act(async () => {
    for (const char of text) {
      const view = p.view();
      if (char === "\n") {
        const init = { key: "Enter", shiftKey: true, bubbles: true, cancelable: true };
        view.dom.dispatchEvent(new KeyboardEvent("keydown", init));
        continue;
      }
      const { from, to } = view.state.selection;
      const insert = () => view.state.tr.insertText(char, from, to);
      if (!view.someProp("handleTextInput", (f) => f(view, from, to, char, insert)))
        view.dispatch(insert());
    }
  });
const all = (p: Panel) => {
  const { doc, selection } = p.view().state;
  const { draft, modelTags } = p.drafts();
  return { doc: doc.toJSON() as unknown, cursor: selection.toJSON() as unknown, draft, modelTags };
};
const SHALOM = String.fromCodePoint(0x05e9, 0x05dc, 0x05d5, 0x05dd);
for (const typed of [
  "hi",
  "    four spaces",
  "\ttab",
  "two  spaces  inside  ",
  "a\n\n\nb",
  "a\n    b",
  "ends with lines\n\n",
  "-   x",
  "- a\n  b",
  "- a\n- b",
  "1.   x",
  "##   x",
  "# title ",
  "> quote\n   more",
  "```\n    a*b\n\n  c",
  "`a  b` and **bold ** and *it*",
  "**bold**",
  "2 * 3 * 4 _x_ \\ [a](b",
  "  @src/__init__.py  ",
  "@GPT-6 ",
  "  @GPT-6  and @GPT-6",
  "-   @GPT-6 x",
  `    ${SHALOM}  ${SHALOM}\n\n\n  ${SHALOM}`,
  `-   ${SHALOM} @GPT-6 `,
]) {
  for (const back of [0, 1]) {
    const where = back ? "in the text" : "at the end";
    void test(`${JSON.stringify(typed)} with the cursor ${where} is the same after a chat change`, async () => {
      const fill = async () => {
        const p = await mountPanel(chat("a"), { models });
        await keys(p, typed);
        await React.act(async () => {
          const { tr, selection } = p.view().state;
          p.view().dispatch(tr.setSelection(TextSelection.create(tr.doc, selection.from - back)));
        });
        return p;
      };
      // This panel never leaves the chat, so its next key is the one to match.
      const stayed = await fill();
      await keys(stayed, "!");
      const p = await fill();
      const before = all(p);
      await p.show(chat("b"));
      await keys(p, "other");
      await p.show(chat("a"));
      assert.deepEqual(all(p), before);
      await keys(p, "!");
      assert.deepEqual(all(p), all(stayed));
      await p.unmount();
      await stayed.unmount();
    });
  }
}

void test("a draft with no kept document opens with the cursor at its end", async () => {
  const p = await mountPanel(chat("a"));
  await p.type("kept");
  const { draftId } = p.drafts();
  await React.act(async () => p.view().focus());
  await React.act(
    async () => void p.drafts().addToChat("f", { text: "added words", modelTags: [], modelParts: [] }),
  );
  await p.show(chat("f"));
  await keys(p, " more");
  assert.equal(p.drafts().draft, "added words more");
  await React.act(async () => p.drafts().setDraftOf(draftId, (text) => `${text} late`));
  await p.show(chat("a"));
  await keys(p, "!");
  assert.equal(p.drafts().draft, "kept late!", "text from outside replaces the kept document");
  await p.unmount();
  const reloaded = await mountPanel(chat("a"), {}, true);
  await keys(reloaded, "!");
  assert.equal(reloaded.drafts().draft, "kept late!!");
  await reloaded.unmount();
});

const listed = [
  { value: "openai/one", label: "Model One" },
  { value: "openai/one-b", label: "Model One B" },
] as unknown as NonNullable<Extra["models"]>;
const undoIn = (p: Panel) => React.act(async () => void undo(p.view().state, p.view().dispatch));
for (const [first, rest, name] of [
  ["@Model O", "ne ", "Model One"],
  ["@Model One", " B ", "Model One B"],
] as const) {
  void test(`${JSON.stringify(first)} typed before a chat change becomes the tag ${name} after it`, async () => {
    const p = await mountPanel(chat("a"), { models: listed });
    await keys(p, first);
    await p.show(chat("b"));
    await keys(p, "other");
    await p.show(chat("a"));
    await keys(p, rest);
    assert.deepEqual(
      p.drafts().modelTags.map(({ label, at }) => [label, at]),
      [[name, [[0, name.length + 1]]]],
    );
    await p.unmount();
  });
}

void test("the first list of models tags a typed name also after a chat change; a later list does not", async () => {
  const extra: Extra = {};
  const p = await mountPanel(chat("a"), extra);
  await keys(p, "@Model One ");
  await p.show(chat("b"));
  extra.models = listed.slice(0, 1);
  await p.show(chat("b"));
  await p.show(chat("a"));
  assert.deepEqual(
    p.drafts().modelTags.map(({ label }) => label),
    ["Model One"],
  );
  await p.show(chat("c"));
  await keys(p, "@Model Two ");
  await p.show(chat("b"));
  extra.models = [...listed, { ...listed[0]!, value: "openai/two", label: "Model Two" }];
  await p.show(chat("c"));
  assert.deepEqual(p.drafts().modelTags, []);
  await p.unmount();
});

void test("each chat keeps its Undo history over chat changes, also when text from outside came", async () => {
  const p = await mountPanel(chat("a"));
  const { draftId } = p.drafts();
  await keys(p, "alpha");
  await p.show(chat("b"));
  await keys(p, "beta");
  await p.show(chat("a"));
  await keys(p, " more");
  await undoIn(p);
  assert.equal(p.drafts().draft, "alpha", "a chat change ends an Undo step");
  await p.show(chat("b"));
  await React.act(async () => p.drafts().setDraftOf(draftId, (text) => `${text} late`));
  await undoIn(p);
  assert.equal(p.drafts().draft, "");
  await undoIn(p);
  assert.equal(p.drafts().draft, "", "nothing of chat a comes here");
  await p.show(chat("a"));
  assert.equal(p.view().state.doc.textContent, "alpha late", "text from outside wins");
  await undoIn(p);
  assert.equal(p.drafts().draft, "alpha");
  await undoIn(p);
  assert.equal(p.drafts().draft, "");
  await p.unmount();
});

// `next dev` uses Strict Mode, which runs the effects of each mount two times.
void test("text from outside stays after a chat change in Strict Mode", async () => {
  const p = await mountPanel(chat("a"), {}, false, React.StrictMode);
  const { draftId } = p.drafts();
  await keys(p, "alpha");
  await p.show(chat("b"));
  await React.act(async () => p.drafts().setDraftOf(draftId, (text) => `${text} late`));
  await p.show(chat("a"));
  assert.equal(p.view().state.doc.textContent, "alpha late");
  await keys(p, "X");
  assert.equal(p.drafts().draft, "alpha lateX");
  await p.unmount();
});

void test("models that load while the chat is away tag its typed name in Strict Mode", async () => {
  const extra: Extra = {};
  const p = await mountPanel(chat("a"), extra, false, React.StrictMode);
  await keys(p, "@Model One ");
  await p.show(chat("b"));
  extra.models = listed;
  await p.show(chat("b"));
  await p.show(chat("a"));
  await keys(p, "x");
  assert.equal(p.drafts().modelTags.length, 1);
  assert.match(chips(p.container), /^@?Model One$/);
  await p.unmount();
});

void test("a chat change keeps no closed editor in memory", async () => {
  setFlagsFromString("--expose-gc");
  const collect = runInNewContext("gc") as () => void;
  const p = await mountPanel(chat("a"));
  const closed: Array<WeakRef<EditorView>> = [];
  for (let round = 0; round < 10; round++) {
    await keys(p, "x");
    closed.push(new WeakRef(p.view()));
    await p.show(chat("b"));
    await p.show(chat("a"));
  }
  for (let pass = 0; pass < 5; pass++) {
    await new Promise((resolve) => setTimeout(resolve, 10));
    collect();
  }
  // React itself can hold the last tree that it showed.
  const alive = closed.filter((view) => view.deref()).length;
  assert.ok(alive <= 2, `${alive} of 10 closed editors are still in memory`);
  await undoIn(p);
  assert.equal(p.drafts().draft, "x".repeat(9), "the Undo history stays");
  await p.unmount();
});

void test("a deleted chat and a sign-out leave no kept document", async () => {
  const p = await mountPanel(chat("a"));
  await p.type("alpha");
  const { draftId, editorDocs } = p.drafts();
  await p.show(chat("b"));
  await p.type("beta");
  assert.equal(editorDocs.get(draftId)?.text, "alpha");
  await React.act(async () => forgetChatDraft("a"));
  assert.equal(editorDocs.has(draftId), false);
  await React.act(async () => clearAllDrafts());
  assert.equal(
    [...editorDocs.values()].some(({ text }) => text),
    false,
  );
  await p.unmount();
});

void test("late text keeps an indented draft plain, and pasted indented code is still code", async () => {
  const p = await mountPanel(chat("a"));
  await p.type("    hi there");
  await React.act(async () => p.drafts().setDraft((text) => `${text} spoken`));
  await p.type("!");
  assert.equal(p.drafts().draft, "    hi there spoken!");
  await p.show(chat("b"));
  const paste = new Event("paste", { bubbles: true, cancelable: true });
  const getData = (type: string) => (type === "text/plain" ? "look:\n\n    a = 1" : "");
  Object.defineProperty(paste, "clipboardData", { value: { getData, files: [], items: [], types: [] } });
  await React.act(async () => void p.view().dom.dispatchEvent(paste));
  assert.equal(p.view().state.doc.lastChild!.type.name, "code_block");
  await p.unmount();
});

void test("Undo brings a deleted tag back with its record, in its own chat only", async () => {
  const p = await mountPanel(chat("b"), { models });
  await fillTagged(p, "a");
  await p.show(chat("a"));
  await React.act(async () => p.view().dispatch(p.view().state.tr.delete(5, 16)));
  assert.equal(chips(p.container), "");
  assert.deepEqual(p.drafts().modelTags, []);
  await React.act(async () => void undo(p.view().state, p.view().dispatch));
  assert.equal(p.drafts().draft, TAGGED);
  assert.deepEqual(p.drafts().modelTags, [TAG]);
  await p.show(chat("b"));
  await React.act(async () => void undo(p.view().state, p.view().dispatch));
  assert.deepEqual([p.drafts().draft, p.drafts().modelTags], ["", []]);
  await p.unmount();
});

void test("late text added to a tagged draft keeps the tag, on and off screen", async () => {
  const p = await mountPanel(chat("b"), { models });
  await fillTagged(p, "a");
  await p.show(chat("a"));
  const { draftId } = p.drafts();
  await React.act(async () => p.drafts().setDraft((text) => `${text} spoken`));
  assert.match(chips(p.container), /GPT-6.*High/s);
  await p.show(chat("b"));
  await React.act(async () => p.drafts().setDraftOf(draftId, (text) => `${text} late`));
  assert.deepEqual(p.drafts().modelTags, []);
  await p.show(chat("a"));
  assert.equal(p.drafts().draft, `${TAGGED} spoken late`);
  assert.deepEqual(p.drafts().modelTags, [TAG]);
  assert.match(chips(p.container), /GPT-6.*High/s);
  await p.unmount();
});

void test("a queued message taken back off screen joins the typed text before a card, and the tag stays", async () => {
  let give: (text: string) => void = () => {};
  const p = await mountPanel(chat("a"), {
    models,
    streaming: true,
    midTurn: {
      steering: [],
      queued: [{ id: "q1", text: "queued words" }],
      queue: () => {},
      steer: () => {},
      remove: () => {},
      edit: () => new Promise<string>((resolve) => (give = resolve)),
    } as unknown as Extra["midTurn"],
  });
  const at = TAG.at!.map(([start, end]) => [start + 2, end + 2] as const);
  await React.act(async () => p.drafts().changeDraft(`  ${TAGGED}`, [{ ...TAG, at }]));
  const card = attachedFile("rows.csv", "a,b");
  await React.act(async () => p.drafts().setDraft((text) => putDatasetChip(text, card, null)));
  assert.match(chips(p.container), /GPT-6.*High/s, "the card does not remove the tag");
  const edit = [...p.container.querySelectorAll("button")].find((b) =>
    /edit/i.test(b.getAttribute("aria-label") ?? b.textContent ?? ""),
  );
  await React.act(async () => edit!.click());
  await p.show(chat("b"));
  await React.act(async () => give("queued words"));
  assert.equal(p.drafts().draft, "");
  await p.show(chat("a"));
  assert.deepEqual(
    [p.drafts().draft, p.drafts().modelTags],
    [joinPastes({ text: `${TAGGED}\nqueued words`, files: [card], pastes: [] }), [TAG]],
  );
  await p.unmount();
});

void test("a pasted key stays with its chat, and never reaches the saved draft", async () => {
  const key = `ghp_${"aBC1".repeat(9)}`;
  dom.window.__APP_ENV__ = { apiUrl: "https://api.test", appVersion: "test", localMode: true };
  const p = await mountPanel(chat("a"));
  const chip = () => p.container.textContent!.includes("Secure the key");
  try {
    await p.type("use this ");
    const paste = new dom.window.Event("paste", { bubbles: true, cancelable: true });
    Object.defineProperty(paste, "clipboardData", { value: { getData: () => key, files: [] } });
    await React.act(async () => void p.view().dom.dispatchEvent(paste));
    assert.equal(p.drafts().pastedSecrets.get(p.drafts().draftId)?.[0]?.value, key);
    assert.ok(chip());
    await p.type("now");
    assert.equal(p.drafts().draft, "use this now");
    await p.show(chat("b"));
    assert.ok(!chip(), "another chat has no chip");
    await p.show(chat("a"));
    assert.ok(chip());
  } finally {
    await p.unmount();
    dom.window.__APP_ENV__ = undefined;
  }
  const saved = JSON.stringify({ ...window.localStorage });
  assert.ok(saved.includes("use this now"), "the draft itself is saved");
  assert.ok(!saved.includes(key));
});
