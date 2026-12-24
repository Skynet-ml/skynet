/*
 * One table for the rule that only a command, a skill or a file that the user typed can act: each way
 * that a model's text comes into the chat's composer, on each path to the agent. It mounts the real
 * drafts and composers in jsdom, with the callbacks of GeneralistPanel.tsx between them and the agent.
 * typed-names.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { AllSelection, TextSelection } from "prosemirror-state";
import { closeHistory, undo } from "prosemirror-history";
import type { EditorView } from "prosemirror-view";
import ts from "typescript";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { show } from "@/shared/ui/agent/__fixtures__/written";
import { withLineComments } from "@/shared/ui/agent/line-comments";
import { asWritten, typedNames, type Message } from "@/shared/ui/agent/model-parts";
import { tagsAfter } from "@/shared/ui/agent/model-tags";
import { midTurnOf, SteerQueue } from "@/shared/ui/agent/steer-queue";
import type { SlashCommand } from "@/shared/ui/agent/slash-commands";
import type { AgentMessage } from "@/shared/ui/agent/types";
import type { DraftView } from "../lib/composer-drafts";
import type { UserInputRequestPayload } from "../lib/types";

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

const { createRoot } = await import("react-dom/client");
const { Composer } = await import("@/shared/ui/agent/composer");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { UserPrefsProvider } = await import("@/features/settings/hooks/use-user-prefs");
const { DEFAULT_DEVICE_PREFS, setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { EditMessageComposer } = await import("./EditMessageComposer");
const { composeTurn } = await import("../hooks/compose-turn");
const { useComposerDrafts } = await import("../hooks/use-composer-drafts");
const { forkSlice } = await import("../lib/fork");
const { carriesPicks, pickInputOption, withLatePicks } = await import("../lib/user-input");

after(() => dom.window.close());

const file = new URL("./GeneralistPanel.tsx", import.meta.url);
const source = readFileSync(file, "utf8");
const tree = ts.createSourceFile(
  "panel.tsx",
  source,
  ts.ScriptTarget.Latest,
  true,
  ts.ScriptKind.TSX,
);

/** The callback that the panel gives to the hook of the variable `name`, or to the prop `name`, on fakes. */
function panelCode(name: string, context: Record<string, unknown>) {
  const hooks: string[] = [];
  const props: string[] = [];
  const visit = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node) && node.name.getText(tree) === name)
      hooks.push((node.initializer as ts.CallExpression).arguments[0]!.getText(tree));
    if (ts.isJsxAttribute(node) && node.name.getText(tree) === name)
      props.push((node.initializer as ts.JsxExpression).expression!.getText(tree));
    ts.forEachChild(node, visit);
  };
  visit(tree);
  const found = hooks.length ? hooks : props;
  assert.equal(found.length, 1, name);
  const code = ts.transpileModule(`(${found[0]})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  return new Function(...Object.keys(context), `return ${code}`)(...Object.values(context));
}

const question = {
  id: "q",
  header: "",
  question: "/new or $deploy?",
  options: [{ label: "/yes", description: "" }],
  multiSelect: false,
};
const LATE = [{ requestId: "late", questions: [question] }] as unknown as UserInputRequestPayload[];
const PICKED = {
  late: { answers: [pickInputOption(question as never, undefined, "/yes")], step: 0 },
};
const PICKS = "> ⟦/new or $deploy?⟧\n⟦/yes⟧\n\n";

const chat = (id: string): DraftView => ({
  owner: "ann",
  conversationId: id,
  sessionKey: id,
  blank: false,
  setup: false,
});
const commands: SlashCommand[] = [
  { name: "name", argHint: "<name>", description: "Rename", needsText: true },
];
const none = () => {};

interface Mode {
  streaming?: boolean;
  late?: boolean;
  dataset?: boolean;
  strict?: boolean;
}

/** The chat's composer, or the edit of `edited`, with each message that goes to the agent in `sent`. */
async function mount(first: string, mode: Mode, messages: AgentMessage[], edited?: AgentMessage) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const Wrap = mode.strict ? React.StrictMode : React.Fragment;
  const sent: string[] = [];
  const outside: Message[] = [];
  const ran: string[] = [];
  const queue = new SteerQueue();
  const take = (path: string) => (message: Message) => {
    outside.push(message);
    sent.push(`${path}: ${show(message)}`);
    return true;
  };
  let closed = 0;
  let drafts!: ReturnType<typeof useComposerDrafts>;
  function Panel({ view }: { view: DraftView }) {
    drafts = useComposerDrafts(view, none);
    const lateInputs = mode.late ? LATE : [];
    const agent = {
      send: take("send"),
      editAndResend: (_index: number, message: Message) => take("edit")(message),
      pendingInputs: [],
      lateInputs,
      midTurn: {
        ...midTurnOf(() => queue, queue.getSnapshot()),
        steer: take("steer"),
        queue: take("queue"),
        interruptWith: take("interrupt"),
      },
    };
    const context = {
      agent,
      lateInputs,
      inputStates: PICKED,
      inputLate: Boolean(mode.late),
      closeLateInputs: () => void closed++,
      pendingInput: null,
      asked: null,
      editingTurn: false,
      compacting: false,
      streaming: Boolean(mode.streaming),
      draft: drafts.draft,
      modelTags: drafts.modelTags,
      modelParts: drafts.modelParts,
      setDraft: drafts.setDraft,
      chatMedia: { ready: () => [], blocked: () => null, filePaths: () => new Map(), clear: none },
      datasetDraft: {
        staging: () => false,
        holds: () => Boolean(mode.dataset),
        take: () => (mode.dataset ? { override: {} } : null),
      },
      sendAfterRender: take("dataset"),
      lineComments: [],
      clearLineComments: none,
      commentsReady: () => true,
      localMenu: { refusal: null },
      msg: () => "choose",
      asWritten,
      carriesPicks,
      composeTurn,
      tagsAfter,
      withLatePicks,
      withLineComments,
    };
    const handleSubmit = panelCode("handleSubmit", context);
    if (edited)
      return (
        <EditMessageComposer
          message={edited}
          messages={messages}
          onSave={panelCode("onSave", {
            ...context,
            index: 0,
            withPicks: panelCode("withPicks", context),
          })}
          onClose={none}
          busy={false}
          webChat={false}
          stageDataset={async () => "staged"}
          wizard={null}
          commands={commands}
          runCommand={(command, arg) => ran.push(`${command.name}:${arg}`)}
        />
      );
    return (
      <Composer
        chatKey={drafts.draftId}
        editorDocs={drafts.editorDocs}
        value={drafts.draft}
        modelTags={drafts.modelTags}
        modelParts={drafts.modelParts}
        onChange={drafts.changeDraft}
        onUpdate={drafts.setDraft}
        onHold={() => drafts.holdDraft(drafts.draftId)}
        onSubmit={handleSubmit}
        onStop={none}
        streaming={context.streaming}
        midTurn={panelCode("midTurn", context)()}
        acceptsMidTurn={panelCode("acceptsMidTurn", { ...context, handleSubmit })}
        suggest={{ messages }}
        slash={{ commands, run: (command, arg) => ran.push(`${command.name}:${arg}`) }}
        sendAriaLabel="send"
      />
    );
  }
  const open = (id: string) =>
    React.act(async () =>
      root.render(
        <Wrap>
          <LocaleProvider initialLocale="en">
            <UserPrefsProvider>
              <Panel view={chat(id)} />
            </UserPrefsProvider>
          </LocaleProvider>
        </Wrap>,
      ),
    );
  await open(first);
  const view = () =>
    (container.querySelector(".ProseMirror") as HTMLElement & { pmView: EditorView }).pmView;
  const end = () =>
    React.act(async () => {
      const { state } = view();
      view().dispatch(state.tr.setSelection(TextSelection.atEnd(state.doc)));
    });
  return {
    open,
    view,
    end,
    sent,
    outside,
    ran,
    closed: () => closed,
    fill: (id: string, messages: AgentMessage[], index: number) =>
      React.act(async () => {
        const { draft, modelTags, modelParts } = forkSlice(messages, index)!;
        drafts.fillChat(id, { text: draft, modelTags, modelParts });
      }),
    press: (key: string) =>
      React.act(async () => {
        view().dom.dispatchEvent(
          new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }),
        );
      }),
    type: (text: string) =>
      React.act(async () => view().dispatch(view().state.tr.insertText(text))),
    unmount: () =>
      React.act(async () => root.unmount()).then(() => {
        container.remove();
      }),
  };
}

type Mounted = Awaited<ReturnType<typeof mount>>;

const stored = (content: string, model: string): AgentMessage => ({
  role: "user",
  content,
  modelParts: [[content.indexOf(model), content.indexOf(model) + model.length]],
});
const reply: AgentMessage = { role: "assistant", content: "ok" };

/** Delete all text as its own Undo step: a user does not do it in the half second that joins two changes. */
const clear = (p: Mounted) =>
  React.act(async () => {
    const { state } = p.view();
    const all = closeHistory(state.tr).setSelection(new AllSelection(state.doc));
    p.view().dispatch(all.deleteSelection());
  });

/** How the text of an earlier message comes into the composer. Each one returns the composer to use. */
const ARRIVALS: Record<
  string,
  (p: Mounted, again: () => Promise<Mounted>, messages: AgentMessage[]) => Promise<Mounted | void>
> = {
  recall: (p) => p.press("ArrowUp"),
  "Up then Down": async (p) => {
    // The user's change makes the recalled text a draft of its own, and Down brings that draft back.
    await p.press("ArrowUp");
    await p.end();
    await p.type(", wait");
    await p.press("ArrowUp");
    assert.equal(p.view().state.doc.textContent.includes("wait"), false);
    await p.press("ArrowDown");
  },
  "chat switch and back": async (p) => {
    await p.press("ArrowUp");
    await p.open("b");
    await p.open("a");
  },
  reload: async (p, again) => {
    await p.press("ArrowUp");
    await p.unmount();
    return again();
  },
  Undo: async (p) => {
    await p.press("ArrowUp");
    await clear(p);
    assert.equal(p.view().state.doc.textContent, "");
    await React.act(async () => void undo(p.view().state, p.view().dispatch));
  },
  "chat switch, then Undo": async (p) => {
    // The other chat's editor closed this one, so the text comes back only from the kept history.
    await p.press("ArrowUp");
    await p.end();
    const recalled = p.view().state.doc;
    await React.act(async () =>
      p.view().dispatch(closeHistory(p.view().state.tr).insertText(", wait")),
    );
    await p.open("b");
    await p.open("a");
    await React.act(async () => void undo(p.view().state, p.view().dispatch));
    assert.equal(String(p.view().state.doc), String(recalled));
    await clear(p);
    await p.open("b");
    await p.open("a");
    assert.equal(p.view().state.doc.textContent, "");
    await React.act(async () => void undo(p.view().state, p.view().dispatch));
  },
  "chat switch, then an edit and a reload": async (p, again) => {
    await p.press("ArrowUp");
    await p.open("b");
    await p.open("a");
    await p.end();
    await p.type(", wait");
    await p.unmount();
    return again();
  },
  fork: async (p, _again, messages) => {
    await p.fill("f", messages, 2);
    await p.open("f");
  },
};

const PATHS: Record<
  string,
  { mode: Mode; keys: string; prefs?: "steer"; sent: string; edit?: boolean }
> = {
  send: { mode: {}, keys: "Enter", sent: "send: " },
  // `next dev` uses Strict Mode, which closes and opens the editor of each mount one more time.
  "send in Strict Mode": { mode: { strict: true }, keys: "Enter", sent: "send: " },
  "late pick": { mode: { late: true }, keys: "Enter", sent: `send: ${PICKS}` },
  queue: { mode: { streaming: true }, keys: "Enter", sent: "queue: " },
  "queue with a late pick": {
    mode: { streaming: true, late: true },
    keys: "Tab",
    sent: `queue: ${PICKS}`,
  },
  steer: { mode: { streaming: true }, keys: "Enter", prefs: "steer", sent: "interrupt: " },
  "mid-turn dataset card": {
    mode: { streaming: true, dataset: true },
    keys: "Enter",
    sent: "dataset: ",
  },
  edit: { mode: { late: true }, keys: "Enter", sent: `edit: ${PICKS}`, edit: true },
};

const TEXTS = ["/name Alpha", "$deploy it", "@src/app.tsx too"];

for (const [path, { mode, keys, prefs, sent, edit }] of Object.entries(PATHS)) {
  for (const [arrival, arrive] of Object.entries(ARRIVALS)) {
    for (const model of TEXTS) {
      void test(`${path}, ${arrival}: ${model}`, async () => {
        window.localStorage.clear();
        setDevicePrefs({ ...DEFAULT_DEVICE_PREFS, followUp: prefs ?? "queue" });
        const messages = [
          { role: "user" as const, content: "first" },
          reply,
          stored(model, model),
          reply,
        ];
        const start = () => mount("a", edit ? {} : mode, messages);
        let p = await start();
        p = (await arrive(p, start, messages)) ?? p;
        await p.end();
        await p.type(" use $mine");
        await p.press(keys);
        assert.deepEqual(p.ran, [], "a command of the model does not run");
        if (edit) {
          // The edit opens the message that this arrival sent.
          const { text, modelParts } = asWritten(p.outside[0]!);
          await p.unmount();
          p = await mount("a", mode, messages, { role: "user", content: text, modelParts });
          await p.end();
          await p.type("!");
          await p.press("Enter");
          assert.deepEqual(p.ran, [], "a command of the model does not run in an edit");
        }
        const typed = `${arrival === "Up then Down" || arrival.includes("then an edit") ? ", wait" : ""} use $mine${edit ? "!" : ""}`;
        assert.deepEqual(p.sent, [`${sent}⟦${model}⟧${typed}`]);
        const message = asWritten(p.outside[0]!);
        assert.deepEqual(
          typedNames(message).map(({ start, end }) => message.text.slice(start, end)),
          ["$mine"],
        );
        if (path === "queue with a late pick") assert.equal(p.closed(), 1, "the late card closes");
        await p.unmount();
      });
    }
  }
}

void test("a command that the user typed runs on each path", async () => {
  for (const { mode, keys, edit } of Object.values(PATHS)) {
    window.localStorage.clear();
    const p = await mount("a", mode, [], edit ? { role: "user", content: "old" } : undefined);
    await React.act(async () => {
      const { state } = p.view();
      p.view().dispatch(state.tr.setSelection(new AllSelection(state.doc)).deleteSelection());
    });
    await p.type("/name Alpha");
    await p.press(keys);
    assert.deepEqual({ ran: p.ran, sent: p.sent }, { ran: ["name:Alpha"], sent: [] });
    await p.unmount();
  }
});
