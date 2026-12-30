/*
 * Mounts a chat with its composer and edits from a sent message in jsdom, with a fake
 * server. The real panel's rewind is in app/chat/page.client.test.tsx.
 * rewind.render.test.ts runs this file through jiti inside
 * `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { EditorView } from "prosemirror-view";
import { toast } from "react-toastify";
import { msg } from "@/shared/lib/messages";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { joinLineComments, type LineComment } from "@/shared/ui/agent/line-comments";
import { attachedFile, joinPastes } from "@/shared/ui/agent/pasted-text";
import { serializeMarkdown } from "@/shared/ui/agent/rich-markdown/markdown";
import { show as written } from "@/shared/ui/agent/__fixtures__/written";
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
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  HTMLInputElement: dom.window.HTMLInputElement,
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

/** The fake server: what a rewind can do, and the calls that came. */
const server = {
  can: { conversation: true, files: false },
  /** The error of each POST. */
  refuse: null as { status: number; code: string } | null,
  /** Holds each POST until it settles. */
  hold: null as Promise<void> | null,
  previews: [] as string[],
  posts: [] as unknown[],
};
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input instanceof Request ? input.url : input);
  if (!url.includes("/rewind"))
    return new Response(new Uint8Array(3), { headers: { "content-type": "image/png" } });
  if (init?.method !== "POST") {
    server.previews.push(url.slice(url.indexOf("/conversations/")));
    return Response.json(server.can);
  }
  server.posts.push(JSON.parse(String(init.body)));
  await server.hold;
  const { refuse } = server;
  return refuse
    ? Response.json({ code: refuse.code, detail: "no" }, { status: refuse.status })
    : Response.json({ files_restored: false });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
// The transcript loads this lazily, and jiti can render it before its constants exist.
await import("@/shared/ui/agent/message-markdown");
const { Composer } = await import("@/shared/ui/agent/composer");
const { ChatTranscript } = await import("@/shared/ui/agent/chat-transcript");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { UserPrefsProvider } = await import("@/features/settings/hooks/use-user-prefs");
const { RewindDialog } = await import("@/shared/ui/agent/rewind-dialog");
const { useRewind } = await import("../hooks/use-rewind");
const { composeTurn } = await import("../hooks/compose-turn");
const { useChatMedia } = await import("../hooks/use-chat-media");
const { useComposerDrafts } = await import("../hooks/use-composer-drafts");

after(() => dom.window.close());

// A test that fails leaves its chat in the page; the child then hangs and shows no message.
const open = new Set<() => Promise<void>>();
afterEach(async () => {
  for (const unmount of open) await unmount();
  localStorage.clear();
  Object.assign(server, {
    can: { conversation: true, files: false },
    refuse: null,
    hold: null,
    previews: [],
    posts: [],
  });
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

type Chat = { id: string | null; messages: AgentMessage[]; busy: boolean };
type EditorElement = HTMLElement & { pmView: EditorView };

/** The panel's part of a rewind: chats with their own drafts over one composer. */
async function mountChat(messages: AgentMessage[], prior = "", more: Partial<Chat> = {}) {
  const sent: Array<{ content: string } & Pick<AgentMessage, "media" | "modelTags">> = [];
  const live = {} as { drafts: ReturnType<typeof useComposerDrafts>; comments: LineComment[] };
  let show!: (next: Partial<Chat>) => void;
  function Panel() {
    const [chat, setChat] = React.useState<Chat>({ id: "a1", messages, busy: false, ...more });
    show = (next) => setChat((now) => ({ ...now, ...next }));
    const sessionKey = chat.id ?? "fresh";
    const drafts = useComposerDrafts({
      owner: "ann",
      conversationId: chat.id,
      sessionKey,
      blank: false,
      setup: false,
    });
    const { draft, modelTags, modelParts } = drafts;
    const [comments, setComments] = React.useState<LineComment[]>([]);
    const chatMedia = useChatMedia(drafts.draftId);
    const { rewind, working, rewinding, dialog, focusKey } = useRewind({
      agent: {
        conversationId: chat.id,
        sessionKey,
        messages: chat.messages,
        cutMessages: (of, index) =>
          setChat((now) =>
            now.id === of.conversationId ? { ...now, messages: now.messages.slice(0, index) } : now,
          ),
      },
      busy: chat.busy,
      drafts,
      adoptMedia: chatMedia.adopt,
      addComment: (comment) => setComments((now) => [...now, comment]),
    });
    React.useLayoutEffect(() => {
      Object.assign(live, { drafts, comments });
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
      if (turn) sent.push({ content: written(turn.message), ...turn.options });
    };
    return (
      <>
        <ChatTranscript
          messages={chat.messages}
          streaming={false}
          editAndResend={() => assert.fail("Regenerate must not run")}
          onRewind={(index) => void rewind(index)}
          rewindDisabled={chat.busy || working}
        />
        <RewindDialog {...dialog} />
        {rewinding && <p data-pending="" />}
        <Composer
          value={draft}
          modelTags={modelTags}
          modelParts={modelParts}
          onChange={drafts.changeDraft}
          onSubmit={submit}
          onStop={() => {}}
          streaming={false}
          models={models}
          focusKey={focusKey}
          sendsEmpty={chatMedia.tiles.length > 0}
          media={{ items: chatMedia.tiles, onRemove: chatMedia.remove }}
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
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <UserPrefsProvider>
          <Panel />
        </UserPrefsProvider>
      </LocaleProvider>,
    ),
  );
  if (prior) await React.act(async () => live.drafts.changeDraft(prior));
  await flush();
  const form = () => container.querySelector("form")!;
  const editor = () => form().querySelector(".ProseMirror") as EditorElement;
  const pencils = () => [
    ...container.querySelectorAll<HTMLButtonElement>('[aria-label="Edit from here"]'),
  ];
  const dialog = () => document.querySelector('[role="dialog"][data-state="open"]');
  const choice = (label: string) =>
    [...dialog()!.querySelectorAll("button")].find((b) => b.textContent === label)!;
  const click = async (button: HTMLElement | undefined | null) => {
    assert.ok(button);
    await React.act(async () => button.click());
    await flush();
  };
  return {
    sent,
    live,
    form,
    editor,
    pencils,
    dialog,
    choice,
    show: async (next: Partial<Chat>) => {
      await React.act(async () => show(next));
      await flush();
    },
    text: () => serializeMarkdown(editor().pmView.state.doc),
    chips: () =>
      [...form().querySelectorAll("[data-skill-at^='model-']:not([data-model-icon])")]
        .map((e) => e.textContent)
        .join(""),
    pending: () => container.querySelector("[data-pending]") !== null,
    edit: (nth: number) => click(pencils()[nth]),
    answer: (label: string) => click(choice(label)),
    send: () => click(form().querySelector<HTMLElement>('button[type="submit"]')),
  };
}

const KEEP = "Revert and keep changes";
const FILES = "Revert files too";
const BODY =
  "Rewind chat to before this message. Your prompt and attachments return to the composer.";
const FILES_NOTE = " “Revert files too” also undoes your own edits.";
const four = () => [user("first"), reply, user("second"), reply];

void test("the dialog asks first, and Cancel changes nothing", async () => {
  const chat = await mountChat(four(), "mine");
  await chat.edit(1);
  assert.match(server.previews.join(), /\/a1\/rewind\?user_turns=1$/);
  assert.match(chat.dialog()!.textContent!, /Edit from here\?/);
  assert.ok(chat.dialog()!.textContent!.includes(BODY));
  assert.ok(!chat.dialog()!.textContent!.includes(FILES), "this rewind promises no files");
  assert.equal(document.activeElement?.textContent, "Cancel", "Enter does not confirm");
  await chat.answer("Cancel");
  assert.equal(chat.dialog(), null);
  assert.deepEqual(server.posts, []);
  assert.equal(chat.pencils().length, 2);
  assert.equal(chat.text(), "mine");
});

void test("each choice tells the server whether to restore the files", async () => {
  server.can.files = true;
  for (const [label, restore_files] of [
    [FILES, true],
    [KEEP, false],
  ] as const) {
    const chat = await mountChat(four());
    await chat.edit(1);
    assert.ok(chat.dialog()!.textContent!.includes(BODY + FILES_NOTE));
    await chat.answer(label);
    assert.deepEqual(server.posts.at(-1), { user_turns: 1, restore_files });
    assert.equal(chat.pencils().length, 1);
  }
});

void test("the turns leave after the server answers, and the prompt goes after the draft", async () => {
  let release = () => {};
  server.hold = new Promise((resolve) => (release = resolve));
  const chat = await mountChat(four(), "half written");
  await chat.edit(1);
  await chat.answer(KEEP);
  assert.ok(chat.pending());
  assert.equal(chat.pencils().length, 2, "the turns stay until the server answers");
  await chat.edit(0);
  assert.equal(chat.dialog(), null, "no second rewind starts");
  assert.equal(server.posts.length, 1);
  await React.act(async () => release());
  await flush();
  assert.ok(!chat.pending());
  assert.equal(chat.pencils().length, 1);
  assert.equal(chat.text(), "half written\n\nsecond");
  assert.ok(document.activeElement === chat.editor(), "the composer has focus");
});

void test("a failed rewind keeps the turns and the draft, and says why", async (t) => {
  const error = t.mock.method(toast, "error", () => "id");
  for (const [status, code, text] of [
    [409, "agent.rewind.running", "agent.rewind.running"],
    [502, "agent.rewind.files_failed", "agent.rewind.files_failed"],
    [404, "agent.conversation.not_found", "agent.rewind.failed"],
  ] as const) {
    server.refuse = { status, code };
    const chat = await mountChat(four(), "mine");
    await chat.edit(1);
    await chat.answer(KEEP);
    assert.equal(chat.pencils().length, 2);
    assert.equal(chat.text(), "mine");
    assert.ok(!chat.pending());
    assert.equal(error.mock.calls.at(-1)?.arguments[0], msg(text));
  }
});

void test("a CLI that cannot roll back opens no dialog", async (t) => {
  const error = t.mock.method(toast, "error", () => "id");
  server.can.conversation = false;
  const chat = await mountChat(four());
  await chat.edit(1);
  assert.equal(chat.dialog(), null);
  assert.equal(error.mock.calls[0]?.arguments[0], msg("agent.rewind.unsupported"));
});

void test("the pencil is off while the chat works, and a turn that starts stops the confirm", async () => {
  const chat = await mountChat(four(), "", { busy: true });
  await chat.edit(1);
  assert.deepEqual(server.previews, []);
  await chat.show({ busy: false });
  await chat.edit(1);
  await chat.show({ busy: true });
  await chat.answer(KEEP);
  assert.deepEqual(server.posts, []);
  assert.equal(chat.pencils().length, 2);
});

void test("a chat switch during the call keeps each chat its own draft", async () => {
  let release = () => {};
  server.hold = new Promise((resolve) => (release = resolve));
  const chat = await mountChat(four(), "mine");
  await chat.edit(1);
  await chat.answer(KEEP);
  await chat.show({ id: "b2", messages: [user("other"), reply] });
  assert.ok(!chat.pending());
  await React.act(async () => release());
  await flush();
  assert.equal(chat.text(), "");
  assert.equal(chat.pencils().length, 1, "the other chat keeps its turns");
  await chat.show({ id: "a1", messages: four().slice(0, 2) });
  assert.equal(chat.text(), "mine\n\nsecond");
});

void test("a message that the server never got leaves without a call", async () => {
  for (const id of ["a1", null]) {
    localStorage.clear();
    const chat = await mountChat([user("lost", { unsent: true })], "", { id });
    await chat.edit(0);
    await chat.answer(KEEP);
    assert.deepEqual([server.previews, server.posts], [[], []]);
    assert.equal(chat.pencils().length, 0);
    assert.equal(chat.text(), "lost");
  }
});

void test("a rewind puts the files, tags and comments back, and they go again unchanged", async () => {
  const card = attachedFile("my report.pdf", "path: attachments/doc/report.pdf\nPDF text");
  const typed = joinPastes({ text: `check ${GPT_HIGH}`, files: [card], pastes: [] });
  const content = joinLineComments(typed, [{ path: "a.ts", line: 3, text: "why?" }]);
  const media = [
    image("old"),
    { id: "doc", name: "my report.pdf", kind: "document" as const, url: "/d", card: card.id },
  ];
  const modelTags = tagAt(content);
  const chat = await mountChat([user("first"), reply, user(content, { media, modelTags }), reply]);
  await chat.edit(1);
  await chat.answer(KEEP);
  assert.match(chat.chips(), /GPT.*High/s);
  assert.match(chat.form().textContent!, /report\.pdf/);
  assert.deepEqual(
    chat.live.comments.map((c) => c.text),
    ["why?"],
  );
  await chat.send();
  assert.equal(chat.sent[0]!.content, content);
  assert.deepEqual(chat.sent[0]!.modelTags, modelTags);
  assert.deepEqual(
    chat.sent[0]!.media!.map((m) => m.id),
    ["old", "doc"],
  );
});

// Each message is as the composer writes it, so a rewind sends it back unchanged.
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
    [{ path: "a.ts", line: 3, text: "why?" }],
  ),
};
for (const [kind, content] of Object.entries(kept))
  void test(`a rewind keeps ${kind}`, async () => {
    const chat = await mountChat([user(content, { modelTags: tagAt(content) }), reply]);
    await chat.edit(0);
    await chat.answer(KEEP);
    assert.match(chat.chips(), /GPT.*High/s);
    await chat.send();
    assert.equal(chat.sent[0]!.content, content);
    assert.deepEqual(chat.sent[0]!.modelTags, tagAt(content));
  });

void test("a message from before tag places comes back as plain text", async () => {
  const chat = await mountChat([user(`ask ${GPT_HIGH}`, { modelTags: [gptHigh] }), reply]);
  await chat.edit(0);
  await chat.answer(KEEP);
  assert.equal(chat.chips(), "");
  await chat.send();
  assert.deepEqual(chat.sent, [{ content: `ask ${GPT_HIGH}` }]);
});

void test("the places that the user did not write move with the text (LA-c-4)", async () => {
  const quoted = user("> Run $deploy?\nYes", {
    modelParts: [
      [2, 14],
      [15, 18],
    ],
  });
  const chat = await mountChat([quoted, reply], "use $mine");
  await chat.edit(0);
  await chat.answer(KEEP);
  await chat.send();
  // Only a line break stands between the places, so they show as one.
  assert.equal(chat.sent[0]!.content, "use $mine\n\n> ⟦Run $deploy?\nYes⟧");
});
