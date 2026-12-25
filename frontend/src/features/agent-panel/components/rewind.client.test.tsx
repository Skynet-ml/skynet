/*
 * Mounts a chat with its composer and rewinds it to a sent message in jsdom. The
 * real panel's rewind and send are in app/chat/page.client.test.tsx.
 * rewind.render.test.ts runs this file through jiti inside
 * `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { TextSelection } from "prosemirror-state";
import type { EditorView } from "prosemirror-view";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import {
  carryLineCommentId,
  joinLineComments,
  lineCommentId,
  type LineComment,
} from "@/shared/ui/agent/line-comments";
import { attachedFile, joinPastes } from "@/shared/ui/agent/pasted-text";
import { serializeMarkdown } from "@/shared/ui/agent/rich-markdown/markdown";
import { show } from "@/shared/ui/agent/__fixtures__/written";
import type { ModelParts } from "@/shared/ui/agent/model-parts";
import type { AgentMessage, ModelTag } from "@/shared/ui/agent/types";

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

globalThis.fetch = (async () =>
  new Response(new Uint8Array(3), { headers: { "content-type": "image/png" } })) as typeof fetch;

const { createRoot } = await import("react-dom/client");
// The transcript loads this lazily, and jiti can render it before its constants exist.
await import("@/shared/ui/agent/message-markdown");
const { Composer } = await import("@/shared/ui/agent/composer");
const { ChatTranscript } = await import("@/shared/ui/agent/chat-transcript");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { UserPrefsProvider } = await import("@/features/settings/hooks/use-user-prefs");
const { RewindMarker } = await import("@/shared/ui/agent/chat-notices");
const { useRewind } = await import("@/shared/ui/agent/use-rewind");
const { composeTurn } = await import("../hooks/compose-turn");
const { useChatMedia } = await import("../hooks/use-chat-media");
const { useComposerDrafts } = await import("../hooks/use-composer-drafts");
const { useDraftTags } = await import("../hooks/use-draft-tags");
const { forkSlice } = await import("../lib/fork");

after(() => dom.window.close());

// A test that fails leaves its chat in the page; the child then hangs and shows no message.
const open = new Set<() => Promise<void>>();
afterEach(async () => {
  for (const unmount of open) await unmount();
});

const models = [
  {
    value: "codex-cli/gpt",
    label: "GPT · Codex",
    name: "GPT",
    source: "Codex",
    efforts: ["low", "medium", "high"],
    defaultEffort: "medium",
  },
] as unknown as NonNullable<React.ComponentProps<typeof Composer>["models"]>;
const GPT_HIGH = "@GPT\u00a0High";
const gptHigh = { value: "codex-cli/gpt", label: "GPT · Codex", effort: "high" };
const tagAt = (text: string): ModelTag[] => {
  const at = text.indexOf(GPT_HIGH);
  return [{ ...gptHigh, at: [[at, at + GPT_HIGH.length]] }];
};
const image = (id: string) => ({ id, name: `${id}.png`, kind: "image" as const, url: "/i" });
const user = (content: string, more: Partial<AgentMessage> = {}): AgentMessage => ({
  role: "user",
  content,
  ...more,
});
const reply: AgentMessage = { role: "assistant", content: "done" };
const flush = () => React.act(() => new Promise<void>((resolve) => setTimeout(resolve, 30)));

type Sent = { index: number | null; content: string } & Pick<AgentMessage, "media" | "modelTags">;
type Props = { chat: string; busy: boolean; messages: AgentMessage[] };
type ChangeComments = (comments: LineComment[]) => LineComment[];
type EditorElement = HTMLElement & { pmView: EditorView };

/** The panel's part of a rewind: a transcript over the chat's one composer. */
async function mountChat(messages: AgentMessage[], prior = "") {
  const sent: Sent[] = [];
  let refuse = false;
  let props: Props = { chat: "one", busy: false, messages };
  const live = {
    fork: () => {},
    comments: (_change: ChangeComments) => {},
    tags: [] as readonly ModelTag[],
    draft: "",
  };
  function Chat({ chat, busy, messages: all }: Props) {
    const [draft, setDraft] = React.useState(prior);
    const [comments, setComments] = React.useState<LineComment[]>([]);
    const { modelTags, modelParts, setModelTags } = useDraftTags(draft);
    const chatMedia = useChatMedia();
    const changeDraft = (text: string, tags?: readonly ModelTag[], parts?: ModelParts) => {
      setDraft(text);
      if (tags) setModelTags(text, tags, parts);
    };
    const { index, rewind, undo, finish, focusKey } = useRewind({
      messages: all,
      chatKey: chat,
      busy,
      draft,
      modelTags,
      modelParts,
      changeDraft,
      media: chatMedia,
      comments: {
        list: comments,
        add: (comment) => setComments((now) => [...now, comment]),
        remove: (comment) => setComments((now) => now.filter((c) => c !== comment)),
      },
    });
    React.useLayoutEffect(() => {
      live.draft = draft;
      live.tags = modelTags;
      live.comments = setComments;
      live.fork = () => {
        const slice = forkSlice(all, 0)!;
        changeDraft(slice.draft, slice.modelTags);
      };
    });
    const submit = () => {
      const turn = composeTurn({
        draft,
        chatMedia,
        staging: () => false,
        lineComments: comments,
        modelTags,
        modelParts,
        compacting: false,
      });
      if (!turn || refuse) return;
      sent.push({ index, content: show(turn.message), ...turn.options });
      finish();
      setDraft("");
      chatMedia.clear(turn.files);
      setComments([]);
    };
    return (
      <>
        <ChatTranscript
          messages={index === null ? all : all.slice(0, index)}
          streaming={false}
          editAndResend={() => assert.fail("Regenerate must not run")}
          onRewind={busy ? undefined : rewind}
          trailing={index !== null && <RewindMarker onUndo={undo} />}
        />
        <Composer
          value={draft}
          modelTags={modelTags}
          modelParts={modelParts}
          onChange={changeDraft}
          onSubmit={submit}
          onStop={() => {}}
          streaming={false}
          models={models}
          focusKey={focusKey}
          sendsEmpty={chatMedia.tiles.length > 0}
          media={{ items: chatMedia.tiles, onRemove: chatMedia.remove }}
          chips={comments.map((c) => (
            <span key={lineCommentId(c)} data-comment="">
              {c.text}
            </span>
          ))}
        />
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
  const render = async (next: Partial<Props> = {}) => {
    props = { ...props, ...next };
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <UserPrefsProvider>
            <Chat {...props} />
          </UserPrefsProvider>
        </LocaleProvider>,
      ),
    );
    await flush();
  };
  await render();
  const form = () => container.querySelector("form")!;
  const editor = () => form().querySelector(".ProseMirror") as EditorElement;
  const buttons = (label: string) => [
    ...container.querySelectorAll<HTMLElement>(`[aria-label="${label}"]`),
  ];
  const undoButton = () =>
    [...container.querySelectorAll("button")].find((b) => b.textContent === "Undo rewind");
  const click = async (button: HTMLElement | undefined) => {
    assert.ok(button);
    await React.act(async () => button.click());
    await flush();
  };
  return {
    sent,
    render,
    form,
    editor,
    live,
    refuse: (value: boolean) => (refuse = value),
    fork: () => React.act(async () => live.fork()),
    text: () => serializeMarkdown(editor().pmView.state.doc),
    chips: () =>
      [...form().querySelectorAll("[data-skill-at^='model-']:not([data-model-icon])")]
        .map((e) => e.textContent)
        .join(""),
    comments: () => [...form().querySelectorAll("[data-comment]")].map((e) => e.textContent),
    changeComments: (change: ChangeComments) => React.act(async () => live.comments(change)),
    /** How many user messages the chat shows. */
    shown: () => buttons("Rewind to here").length,
    marker: () => undoButton() !== undefined,
    rewind: (nth: number) => click(buttons("Rewind to here")[nth]),
    undo: () => click(undoButton()),
    send: () => click(form().querySelector<HTMLElement>('button[type="submit"]')!),
    clear: () =>
      React.act(async () => {
        const view = editor().pmView;
        view.dispatch(view.state.tr.delete(0, view.state.doc.content.size));
      }),
    /** Writes `text` over the last `count` characters. */
    over: (count: number, text: string) =>
      React.act(async () => {
        const view = editor().pmView;
        const end = TextSelection.atEnd(view.state.doc).to;
        view.dispatch(view.state.tr.insertText(text, end - count, end));
      }),
    /** Types at the end of the composer. */
    keys: (text: string) =>
      React.act(async () => {
        const view = editor().pmView;
        view.dispatch(view.state.tr.setSelection(TextSelection.atEnd(view.state.doc)));
        for (const char of text) view.dispatch(view.state.tr.insertText(char));
      }),
  };
}

void test("a rewind hides the turns and puts the text, files, tags and comments in the composer", async () => {
  const card = attachedFile("my report.pdf", "path: attachments/doc/report.pdf\nPDF text");
  const typed = joinPastes({ text: `check ${GPT_HIGH}`, files: [card], pastes: [] });
  const content = joinLineComments(typed, [{ path: "a.ts", line: 3, text: "why?" }]);
  const media = [
    image("old"),
    { id: "doc", name: "my report.pdf", kind: "document" as const, url: "/d", card: card.id },
  ];
  const modelTags = tagAt(content);
  const chat = await mountChat([user("first"), reply, user(content, { media, modelTags }), reply]);
  await chat.rewind(1);
  assert.equal(chat.shown(), 1);
  assert.ok(chat.marker());
  assert.match(chat.text(), /^check @GPT/);
  assert.match(chat.chips(), /GPT.*High/s);
  assert.match(chat.form().textContent!, /report\.pdf/);
  assert.match(chat.form().textContent!, /why\?/);
  assert.ok(document.activeElement === chat.editor(), "the composer has focus");
  await chat.send();
  assert.equal(chat.sent.length, 1);
  const [turn] = chat.sent;
  assert.equal(turn!.index, 2);
  assert.equal(turn!.content, content);
  assert.deepEqual(turn!.modelTags, modelTags);
  assert.deepEqual(
    turn!.media!.map((m) => m.id),
    ["old", "doc"],
  );
  assert.equal(chat.live.draft, "");
});

void test("Undo shows the turns again and gives back the draft that was there", async () => {
  const chat = await mountChat([user("first", { media: [image("old")] }), reply], "half written");
  await chat.rewind(0);
  assert.equal(chat.text(), "first\n\nhalf written", "the draft is kept under the message");
  await chat.undo();
  assert.equal(chat.text(), "half written");
  assert.equal(chat.shown(), 1);
  assert.ok(!chat.marker());
  await chat.send();
  assert.deepEqual(chat.sent, [{ index: null, content: "half written" }], "the file left too");
});

void test("Undo keeps a message that the user changed, and a new rewind does not repeat it", async () => {
  const chat = await mountChat([user("first"), reply]);
  await chat.rewind(0);
  await chat.keys(" and more");
  await chat.undo();
  assert.equal(chat.text(), "first and more");
  assert.equal(chat.shown(), 1);
  await chat.rewind(0);
  assert.equal(chat.text(), "first and more");
});

void test("a rewind keeps a message that the unsent draft starts with by chance", async () => {
  const chat = await mountChat([user("fix"), reply], "fixture path is wrong");
  await chat.rewind(0);
  assert.equal(chat.text(), "fix\n\nfixture path is wrong");
  await chat.send();
  assert.equal(chat.sent[0]!.content, "fix\n\nfixture path is wrong");
});

void test("a rewind keeps a message whose left text the user deleted", async () => {
  const chat = await mountChat([user("fix"), reply]);
  await chat.rewind(0);
  await chat.keys(" it");
  await chat.undo();
  await chat.clear();
  await chat.keys("fixture path is wrong");
  await chat.rewind(0);
  assert.equal(chat.text(), "fix\n\nfixture path is wrong");
});

void test("a rewind to another message and back does not repeat a changed one", async () => {
  const chat = await mountChat([user("first"), reply, user("second"), reply]);
  await chat.rewind(1);
  await chat.keys(" and more");
  await chat.rewind(0);
  assert.equal(chat.text(), "first\n\nsecond and more");
  await chat.undo();
  await chat.rewind(1);
  assert.equal(chat.text(), "second and more");
});

const why = { path: "a.ts", line: 3, text: "why?" };
const noted = joinLineComments("first", [why]);
// As the panel does: a changed or moved comment is a new object with the same id.
const reword: ChangeComments = (all) =>
  all.map((c) => carryLineCommentId(c, { ...c, text: "changed" }));
const move: ChangeComments = (all) =>
  all.map((c) => carryLineCommentId(c, { ...c, line: c.line + 1 }));

void test("a new rewind does not repeat a line comment that is still in the composer", async () => {
  const chat = await mountChat([user(noted), reply]);
  await chat.rewind(0);
  await chat.keys(" and more");
  await chat.undo();
  assert.deepEqual(chat.comments(), ["why?"]);
  for (let again = 0; again < 2; again++) {
    await chat.rewind(0);
    assert.deepEqual(chat.comments(), ["why?"]);
    await chat.undo();
    assert.deepEqual(chat.comments(), ["why?"], "Undo keeps what was there before the rewind");
  }
  await chat.rewind(0);
  await chat.send();
  assert.equal(chat.sent[0]!.content, noted.replace("first", "first and more"));
});

void test("a new rewind keeps a line comment that the user changed", async () => {
  const chat = await mountChat([user(noted), reply]);
  await chat.rewind(0);
  await chat.changeComments(reword);
  await chat.undo();
  await chat.rewind(0);
  assert.deepEqual(chat.comments(), ["changed"]);
});

void test("a line comment that a rewind puts back says that its line is not certain", async () => {
  // The turns after the message can move the line. Only a changes card sends the line's text.
  const quoted = { path: "b.ts", line: 41, text: "and this?", quote: "beta" };
  const chat = await mountChat([user(joinLineComments("first", [why, quoted])), reply]);
  await chat.rewind(0);
  let marks: unknown[] = [];
  await chat.changeComments((all) => {
    marks = all.map((c) => [c.line, !!c.changed]);
    return all;
  });
  assert.deepEqual(marks, [
    [3, false],
    [41, true],
  ]);
});

void test("a new rewind brings back a line comment that the user removed", async () => {
  const chat = await mountChat([user(noted), reply]);
  await chat.rewind(0);
  await chat.keys(" and more");
  await chat.undo();
  await chat.changeComments(() => []);
  await chat.rewind(0);
  assert.deepEqual(chat.comments(), ["why?"]);
});

void test("a rewind to another message and back shows a line comment once", async () => {
  const chat = await mountChat([user("zero"), reply, user(noted), reply]);
  await chat.rewind(1);
  await chat.rewind(0);
  assert.deepEqual(chat.comments(), []);
  await chat.undo();
  await chat.rewind(1);
  assert.deepEqual(chat.comments(), ["why?"]);
  await chat.keys(" and more");
  await chat.rewind(0);
  await chat.undo();
  await chat.rewind(1);
  assert.deepEqual(chat.comments(), ["why?"]);
});

// No comment is lost, doubled or in another chat. A comment stays after the rewind only when the
// user changed it or the text around it.
for (const typed of [false, true])
  for (const [kind, change] of Object.entries({
    kept: (all: LineComment[]) => all,
    changed: reword,
    moved: move,
    removed: () => [],
  }))
    for (const end of ["Undo", "another chat"])
      void test(`${typed ? "changed" : "same"} text, a ${kind} comment, then ${end}`, async () => {
        const second = joinLineComments("second", [why]);
        const one = [user(noted), reply, user(second), reply];
        const stays =
          kind === "changed" ? ["changed"] : typed && kind !== "removed" ? ["why?"] : [];
        const again = kind === "changed" ? ["changed", "why?"] : ["why?"];
        for (const target of [0, 1]) {
          const chat = await mountChat(one);
          await chat.rewind(0);
          if (typed) await chat.keys(" and more");
          await chat.changeComments(change);
          if (end === "Undo") await chat.undo();
          else await chat.render({ chat: "two", messages: [user("other"), reply, user(second)] });
          assert.deepEqual(chat.comments(), stays);
          if (end !== "Undo" && target === 0) await chat.render({ chat: "one again", messages: one });
          await chat.rewind(target);
          const expected = target === 0 && kind === "changed" ? ["changed"] : again;
          assert.deepEqual(chat.comments(), expected);
          await chat.send();
          assert.equal(
            chat.sent[0]!.content.match(/<line_comment /g)!.length,
            expected.length,
            "the sent message has the same comments",
          );
        }
      });

void test("a new rewind brings back one of two equal line comments", async () => {
  const chat = await mountChat([user(joinLineComments("first", [why, why])), reply]);
  await chat.rewind(0);
  await chat.keys(" and more");
  await chat.undo();
  await chat.changeComments((all) => all.slice(1));
  await chat.rewind(0);
  assert.deepEqual(chat.comments(), ["why?", "why?"]);
});

void test("a line comment that stands for two messages comes back for neither", async () => {
  const chat = await mountChat([
    user(noted),
    reply,
    user(joinLineComments("second", [why])),
    reply,
  ]);
  await chat.rewind(0);
  await chat.keys(" and more");
  await chat.undo();
  await chat.rewind(1);
  assert.deepEqual(chat.comments(), ["why?"]);
  await chat.changeComments(reword);
  await chat.undo();
  for (const target of [1, 0]) {
    await chat.rewind(target);
    assert.deepEqual(chat.comments(), ["changed"]);
    await chat.undo();
  }
});

void test("a second rewind replaces the message of the first", async () => {
  const chat = await mountChat([user("first"), reply, user("second"), reply], "mine");
  await chat.rewind(1);
  await chat.rewind(0);
  assert.equal(chat.text(), "first\n\nmine");
  await chat.undo();
  assert.equal(chat.text(), "mine");
  assert.equal(chat.shown(), 2);
});

void test("a turn that starts, or a changed chat, ends the rewind and keeps the text", async () => {
  const messages = [user("first"), reply];
  for (const next of [{ busy: true }, { messages: [...messages, user("from a phone"), reply] }]) {
    const chat = await mountChat(messages);
    await chat.rewind(0);
    await chat.render(next);
    assert.ok(!chat.marker());
    assert.equal(chat.text(), "first");
    await chat.render({ busy: false, messages });
    assert.ok(!chat.marker(), "it does not come back");
  }
});

void test("another chat ends the rewind and does not get its message", async () => {
  const chat = await mountChat([user("first"), reply], "mine");
  await chat.rewind(0);
  await chat.render({ chat: "two", messages: [user("other"), reply] });
  assert.ok(!chat.marker());
  assert.equal(chat.text(), "mine");
});

void test("a refused send keeps the rewind and the message", async () => {
  const chat = await mountChat([user("first"), reply]);
  chat.refuse(true);
  await chat.rewind(0);
  await chat.send();
  assert.ok(chat.marker());
  assert.equal(chat.text(), "first");
});

// Each message is as the composer writes it, so a rewind sends it back unchanged.
const comment = { path: "a.ts", line: 3, text: "why?" };
const kept: Record<string, string> = {
  "bold beside the tag": `**ask** ${GPT_HIGH} **to check** @src/__init__.py`,
  "bold over the tag": `**ask ${GPT_HIGH} now** and read @src/app.ts`,
  "code, a link and a mention with a star": `run \`a*b\` ${GPT_HIGH} with @src/a\\*b.ts and [docs](https://a.test/x_y)`,
  "a list and a strike": `- first *thing*\n- ~~old~~ ${GPT_HIGH} reads @src/__init__.py`,
  "a file card": joinPastes({
    text: `ask ${GPT_HIGH} now`,
    files: [attachedFile("a.txt", "words\nor @GPT")],
    pastes: [],
  }),
  "a paste card": joinPastes({
    text: `ask ${GPT_HIGH} now`,
    files: [],
    pastes: [`or ${GPT_HIGH}`],
  }),
  "a card and a line comment": joinLineComments(
    joinPastes({ text: `ask ${GPT_HIGH} now`, files: [], pastes: ["words"] }),
    [comment],
  ),
};
for (const [kind, content] of Object.entries(kept))
  void test(`a rewind keeps ${kind}`, async () => {
    const chat = await mountChat([user(content, { modelTags: tagAt(content) }), reply]);
    await chat.rewind(0);
    assert.match(chat.chips(), /GPT.*High/s);
    await chat.send();
    assert.equal(chat.sent[0]!.content, content);
    assert.deepEqual(chat.sent[0]!.modelTags, tagAt(content));
  });

void test("a message from before tag places comes back as plain text", async () => {
  const chat = await mountChat([user(`ask ${GPT_HIGH}`, { modelTags: [gptHigh] }), reply]);
  await chat.rewind(0);
  assert.equal(chat.chips(), "");
  await chat.send();
  assert.deepEqual(chat.sent, [{ index: 0, content: `ask ${GPT_HIGH}` }]);
});

void test("a fork of a message with space first and a card shows its tag", async () => {
  const content = joinPastes({ text: `  ask ${GPT_HIGH} now`, files: [], pastes: ["words"] });
  const chat = await mountChat([user(content, { modelTags: tagAt(content) }), reply]);
  await chat.fork();
  assert.match(chat.chips(), /GPT.*High/s);
  assert.deepEqual(
    chat.live.tags.flatMap((t) => t.at!.map(([a, b]) => chat.live.draft.slice(a, b))),
    [GPT_HIGH],
  );
});

const quoted = user("> Run $deploy?\nYes", {
  modelParts: [
    [2, 14],
    [15, 18],
  ],
});

void test("a rewound message keeps the places that the user did not write (LA-c-4)", async () => {
  const chat = await mountChat([quoted, reply], "use $mine");
  await chat.rewind(0);
  await chat.undo();
  assert.equal(chat.text(), "use $mine");
  await chat.send();
  assert.equal(chat.sent[0]!.content, "use $mine", "the user's own draft stays the user's");

  await chat.rewind(0);
  assert.ok(!chat.editor().textContent!.includes("\u2063"));
  // The user writes over "Yes" and keeps the question.
  await chat.over(3, "The app, and @src/app.tsx");
  await chat.send();
  assert.match(chat.sent[1]!.content, /^> ⟦Run \$deploy\?⟧\n> The app, and @src\/app\.tsx$/);
});

void test("a rewind over a draft keeps the model's places of both", async () => {
  const chat = await mountChat([quoted, reply, user("/name Beta", { modelParts: [[0, 10]] }), reply]);
  // The first rewind leaves its changed text in the composer.
  await chat.rewind(1);
  await chat.keys(" mine");
  await chat.undo();
  await chat.rewind(0);
  await chat.send();
  assert.equal(chat.sent[0]!.index, 0);
  // Only line breaks stand between the places, so they show as one.
  assert.equal(chat.sent[0]!.content, "> ⟦Run $deploy?\nYes\n\n/name Beta⟧ mine");
});

/** Each chat has a draft of its own, as in the panel. */
async function mountDrafts() {
  const at = {} as {
    drafts: ReturnType<typeof useComposerDrafts>;
    rewound: ReturnType<typeof useRewind>;
  };
  function Panel({ chat }: { chat: string }) {
    const drafts = useComposerDrafts({
      owner: "ann",
      conversationId: chat,
      sessionKey: chat,
      blank: false,
      setup: false,
    });
    const rewound = useRewind({
      messages: chat === "a" ? [quoted, reply] : [user("other"), reply],
      chatKey: chat,
      busy: false,
      draftKey: drafts.draftId,
      draft: drafts.draft,
      modelTags: drafts.modelTags,
      modelParts: drafts.modelParts,
      changeDraft: drafts.changeDraft,
    });
    React.useLayoutEffect(() => {
      Object.assign(at, { drafts, rewound });
    });
    return null;
  }
  localStorage.clear();
  const root = createRoot(document.createElement("div"));
  const unmount = async () => {
    open.delete(unmount);
    await React.act(async () => root.unmount());
  };
  open.add(unmount);
  return {
    at,
    show: (chat: string) => React.act(async () => root.render(<Panel chat={chat} />)),
    act: (work: () => void) => React.act(async () => work()),
  };
}

void test("a chat switch gives each chat back its own draft", async () => {
  const { at, show: open, act } = await mountDrafts();
  await open("b");
  await act(() => at.drafts.changeDraft("only b"));
  await open("a");
  await act(() => at.drafts.changeDraft("$mine", [], [[0, 5]]));
  await act(() => at.rewound.rewind(0));
  assert.match(at.drafts.draft, /Yes\n\n\$mine$/);
  await open("b");
  assert.equal(at.rewound.index, null);
  assert.equal(at.drafts.draft, "only b");
  await open("a");
  assert.equal(at.rewound.index, null);
  assert.equal(at.drafts.draft, "$mine");
  assert.deepEqual(at.drafts.modelParts, [[0, 5]]);
});

void test("a chat switch leaves a changed rewind text in its own chat, and it does not repeat", async () => {
  const { at, show: open, act } = await mountDrafts();
  await open("a");
  await act(() => at.rewound.rewind(0));
  const changed = `${at.drafts.draft} and more`;
  await act(() => at.drafts.setDraft(changed));
  await open("b");
  assert.equal(at.drafts.draft, "");
  await open("a");
  assert.equal(at.drafts.draft, changed);
  await act(() => at.rewound.rewind(0));
  assert.equal(at.drafts.draft, changed);
});
