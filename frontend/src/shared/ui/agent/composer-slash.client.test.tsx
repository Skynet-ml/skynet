/*
 * Mounts the composer in jsdom to check the keys that send a slash command,
 * and the draft's attachment row.
 * composer.render.test.ts spawns it through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { File as NodeFile } from "node:buffer";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { JSDOM } from "jsdom";
import { msg } from "@/shared/lib/messages";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { saveSuggestion, suggestSignature } from "./next-prompt";
import { modelTokens, tagRecords, type TaggableModel } from "./model-tags";
import type { ModelTag } from "./types";
import { midTurnOf, SteerQueue } from "./steer-queue";
import { labelsOnlyValue, type SlashCommand, type SlashOption } from "./slash-commands";
import { attachedFile, joinPastes, splitPastes } from "./pasted-text";
import { joinLineComments } from "./line-comments";
import { closeHistory, redo, undo } from "prosemirror-history";
import type { EditorView } from "prosemirror-view";
import { TextSelection } from "prosemirror-state";
import { parseMarkdown, serializeMarkdown } from "./rich-markdown/markdown";
import { show } from "./__fixtures__/written";
import { asMessage, type Message, type ModelParts, type Written } from "./model-parts";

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
// The provider logos' package reads these when a model tag loads it.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  DOMRect: dom.window.DOMRect,
  customElements: dom.window.customElements,
});
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
// ProseMirror measures the caret; jsdom has no layout, so every box is empty.
const emptyRect = () => ({ x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 });
for (const proto of [dom.window.Range.prototype, dom.window.Element.prototype] as never[]) {
  Object.assign(proto, { getClientRects: () => [], getBoundingClientRect: emptyRect });
}
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { Composer } = await import("./composer");
const { sentDraft } = await import("./sent-draft");
const { useDraftTags } = await import("@/features/agent-panel/hooks/use-draft-tags");
const { putDatasetChip } = await import("@/features/agent-panel/lib/dataset-chip");
const { DEFAULT_DEVICE_PREFS, setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { setKeyRules } = await import("@/shared/lib/key-rules");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { UserPrefsProvider } = await import("@/features/settings/hooks/use-user-prefs");
const { ToastContainer } = await import("react-toastify");

after(() => dom.window.close());

// A test that fails leaves its composer in the page; without this the next tests fail too.
const open = new Set<() => Promise<void>>();
afterEach(async () => {
  onRun = null;
  localStorage.clear();
  for (const unmount of open) await unmount();
});
/** Unmount a root and remove its element. */
function unmounter(root: ReturnType<typeof createRoot>, container: HTMLElement) {
  const unmount = async () => {
    open.delete(unmount);
    await React.act(async () => root.unmount());
    container.remove();
  };
  open.add(unmount);
  return unmount;
}

const commands: SlashCommand[] = [
  { name: "name", argHint: "<name>", description: "Rename", needsText: true },
  { name: "new", description: "New chat" },
  {
    name: "model",
    argHint: "<model>",
    description: "Model",
    options: [
      { value: "a/one", label: "One" },
      { value: "a/two", label: "Two" },
    ],
  },
  // A model without effort levels hides /thinking.
  { name: "thinking", argHint: "<level>", description: "Effort", hidden: true },
];

// The commands the next render reads; a test can change them mid-mount.
let liveCommands = commands;
// What a command does to the draft when it runs, as /fork does; a test can set it.
let onRun: ((setDraft: (text: string) => void) => void) | null = null;

type EditorElement = HTMLElement & { pmView: EditorView };

interface Mounted {
  editor: EditorElement;
  value: () => string;
  ran: string[];
  sent: string[];
  drafts: string[];
  press: (key: string, init?: KeyboardEventInit) => Promise<void>;
  type: (text: string) => Promise<void>;
  /** Types each character as the user does. */
  keys: (text: string) => Promise<void>;
  /** The draft, with ⟦ ⟧ around what the user did not write. */
  shown: () => string;
  /** The tags that the composer gave with its last change. */
  tags: () => readonly ModelTag[];
  /** Changes the draft from outside, as a send that clears it does. */
  set: (text: string) => Promise<void>;
  /** Gives the composer another list of models. */
  models: (models: NonNullable<ComposerProps["models"]>) => Promise<void>;
  unmount: () => Promise<void>;
}

type ComposerProps = React.ComponentProps<typeof Composer>;
type SetDraft = (text: string, tags?: readonly ModelTag[], parts?: ModelParts) => void;
interface Live {
  draft: Written;
  tags: readonly ModelTag[];
  set: SetDraft;
  setModels: (models: ComposerProps["models"]) => void;
}

// Keeps the draft in state, as the chat panels do, so typed text reaches the composer.
function Controlled({
  initial,
  extra,
  onLive,
  onDraft,
  children,
}: {
  initial: string;
  extra?: Partial<ComposerProps>;
  onLive: (part: Partial<Live>) => void;
  onDraft: (text: string) => void;
  children: (
    value: string,
    setValue: SetDraft,
    more: Pick<ComposerProps, "modelTags" | "modelParts" | "models">,
  ) => React.ReactNode;
}) {
  const [draft, setDraft] = React.useState({
    value: initial,
    tags: extra?.modelTags ?? [],
    parts: extra?.modelParts ?? [],
  });
  const [models, setModels] = React.useState(extra?.models);
  const setValue: SetDraft = (text, tags = [], parts = []) => {
    onDraft(text);
    onLive({ tags, draft: { text, modelParts: parts } });
    setDraft({ value: text, tags, parts });
  };
  React.useLayoutEffect(() => {
    onLive({ set: setValue, setModels });
  });
  return children(draft.value, setValue, { modelTags: draft.tags, modelParts: draft.parts, models });
}

async function mount(
  draft: string,
  streaming: boolean,
  suggest?: React.ComponentProps<typeof Composer>["suggest"],
  mentions?: readonly string[],
  extra?: Partial<React.ComponentProps<typeof Composer>>,
): Promise<Mounted> {
  const ran: string[] = [];
  const sent: string[] = [];
  const drafts: string[] = [];
  const live: Live = {
    draft: { text: draft, modelParts: extra?.modelParts ?? [] },
    tags: extra?.modelTags ?? [],
    set: () => {},
    setModels: () => {},
  };
  const store = new SteerQueue();
  const midTurn = {
    ...midTurnOf(() => store, store.getSnapshot()),
    canSteer: true,
    steer: (message: Message) => sent.push(`steer:${show(message)}`),
    queue: (message: Message) => sent.push(`queue:${show(message)}`),
  };
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      <LocaleProvider initialLocale="en">
        <UserPrefsProvider>
          <Controlled
            initial={draft}
            extra={extra}
            onLive={(part) => Object.assign(live, part)}
            onDraft={(text) => drafts.push(text)}
          >
            {(value, setValue, more) => (
              <Composer
                value={value}
                onChange={setValue}
                onSubmit={() => sent.push("submit")}
                onStop={() => {}}
                streaming={streaming}
                midTurn={midTurn}
                suggest={suggest}
                mentions={mentions}
                {...extra}
                {...more}
                slash={{
                  commands: liveCommands,
                  run: (c, arg, fromMenu) => {
                    // A labels-only command resolves its value as the panel does.
                    const value = c.labelsOnly
                      ? (labelsOnlyValue(c, arg, fromMenu) ?? "none")
                      : arg;
                    ran.push(`${c.name}:${value}`);
                    onRun?.(setValue);
                  },
                }}
              />
            )}
          </Controlled>
          <ToastContainer />
        </UserPrefsProvider>
      </LocaleProvider>,
    );
  });
  const editor = container.querySelector(".ProseMirror") as EditorElement;
  return {
    editor,
    ran,
    sent,
    drafts,
    value: () => serializeMarkdown(editor.pmView.state.doc),
    press: async (key, init) => {
      await React.act(async () => {
        editor.dispatchEvent(
          new dom.window.KeyboardEvent("keydown", {
            key,
            bubbles: true,
            cancelable: true,
            ...init,
          }),
        );
      });
    },
    // Replaces the draft in one program edit and puts the caret at its end.
    type: async (text) => {
      await React.act(async () => {
        const view = editor.pmView;
        const tr = view.state.tr.replaceWith(
          0,
          view.state.doc.content.size,
          parseMarkdown(text).content,
        );
        view.dispatch(tr.setSelection(TextSelection.atEnd(tr.doc)));
      });
    },
    keys: async (text) => {
      await React.act(async () => {
        const view = editor.pmView;
        for (const char of text) {
          const { from, to } = view.state.selection;
          const insert = () => view.state.tr.insertText(char, from, to);
          if (!view.someProp("handleTextInput", (f) => f(view, from, to, char, insert)))
            view.dispatch(insert());
        }
      });
    },
    tags: () => live.tags,
    shown: () => show(live.draft),
    set: async (text) => React.act(async () => live.set(text)),
    models: async (models) => React.act(async () => live.setModels(models)),
    unmount: unmounter(root, container),
  };
}

async function pressDuringReply(draft: string, key: string) {
  const composer = await mount(draft, true);
  await composer.press(key);
  await composer.unmount();
  return { ran: composer.ran, sent: composer.sent };
}

const listbox = () => document.querySelector('[role="listbox"]');

void test("Enter during a reply runs a slash command instead of steering it", async () => {
  assert.deepEqual(await pressDuringReply("/name Release notes", "Enter"), {
    ran: ["name:Release notes"],
    sent: [],
  });
});

void test("Tab during a reply runs a slash command instead of queueing it", async () => {
  assert.deepEqual(await pressDuringReply("/name Release notes", "Tab"), {
    ran: ["name:Release notes"],
    sent: [],
  });
});

void test("Enter during a reply queues a normal message", async () => {
  assert.deepEqual(await pressDuringReply("/new idea for later", "Enter"), {
    ran: [],
    sent: ["queue:/new idea for later"],
  });
});

void test("a sent message taken back and edited keeps the places of the model's names", async () => {
  const messages = [
    { role: "user" as const, content: "> Run $deploy?\nNo", modelParts: [[2, 14]] as Array<[number, number]> },
    { role: "assistant" as const, content: "ok" },
  ];
  for (const streaming of [false, true]) {
    const composer = await mount("", streaming, { messages } as never);
    await composer.press("ArrowUp");
    assert.match(composer.value(), /deploy/);
    await React.act(async () => {
      const view = composer.editor.pmView;
      view.dispatch(view.state.tr.setSelection(TextSelection.atEnd(view.state.doc)));
    });
    await composer.keys(", use @src/app.tsx");
    await composer.press("Enter");
    // The panel sends the draft that it holds.
    const text = streaming ? composer.sent[0]! : composer.shown();
    assert.match(text, /⟦Run \$deploy\?⟧/);
    assert.match(text, /No, use @src\/app\.tsx$/);
    await composer.unmount();
  }
});

void test("Enter during a reply quietly refuses a message while files wait", async () => {
  for (const draft of ["see this", ""]) {
    const composer = await mount(draft, true, undefined, undefined, { mediaWaiting: true });
    await composer.press("Enter");
    await composer.press("Tab");
    await React.act(async () => new Promise((resolve) => setTimeout(resolve, 50)));
    assert.deepEqual({ sent: composer.sent, drafts: composer.drafts }, { sent: [], drafts: [] });
    assert.equal(document.querySelector(".Toastify__toast"), null, draft);
    await composer.unmount();
  }
});

void test("a hidden command neither runs nor goes to the agent as text", async () => {
  const idle = await mount("/thinking high", false);
  await idle.press("Enter");
  await idle.unmount();
  assert.deepEqual(
    { ran: idle.ran, sent: idle.sent, drafts: idle.drafts },
    {
      ran: [],
      sent: [],
      drafts: [""],
    },
  );
  assert.deepEqual(await pressDuringReply("/thinking high", "Enter"), { ran: [], sent: [] });
});

void test("the menu shows only while the editor has focus", async () => {
  const composer = await mount("/", false);
  assert.equal(listbox(), null);
  await React.act(async () => composer.editor.focus());
  assert.ok(listbox());
  // A hidden command stays out of the list.
  assert.deepEqual(
    [...document.querySelectorAll('[role="option"]')].map((o) => o.textContent),
    ["/nameRename", "/newNew chat", "/modelModel"],
  );
  // The command list shows no "Commands" header; only the listbox label names it.
  assert.deepEqual(
    [...(listbox()?.children ?? [])].map((c) => c.getAttribute("role")),
    ["option", "option", "option"],
  );
  assert.equal(listbox()?.getAttribute("aria-label"), "Commands");
  await React.act(async () => composer.editor.blur());
  assert.equal(listbox(), null);
  await composer.unmount();
});

void test("Enter on a partial command name runs the highlighted command", async () => {
  const partial = await mount("/ne", false);
  await React.act(async () => partial.editor.focus());
  await partial.press("Enter");
  await partial.unmount();
  assert.deepEqual(partial.ran, ["new:"]);
});

void test("Enter on a command that needs an argument fills the draft and runs nothing", async () => {
  const composer = await mount("/na", false);
  await React.act(async () => composer.editor.focus());
  await composer.press("Enter");
  await composer.unmount();
  assert.deepEqual({ ran: composer.ran, drafts: composer.drafts }, { ran: [], drafts: ["/name "] });
});

void test("Enter on a command with options opens its picker, and Enter there runs the option", async () => {
  const composer = await mount("/mo", false);
  await React.act(async () => composer.editor.focus());
  await composer.press("Enter");
  assert.deepEqual(composer.ran, []);
  const rows = [...document.querySelectorAll('[role="option"]')].map((o) => o.textContent ?? "");
  assert.equal(rows.length, 2);
  assert.match(rows[0]!, /One/);
  await composer.press("ArrowDown");
  await composer.press("Enter");
  assert.deepEqual(composer.ran, ["model:a/two"]);
  await composer.unmount();
});

void test("a blur closes the picker and clears its filter text from the draft", async () => {
  const composer = await mount("/mo", false);
  await React.act(async () => composer.editor.focus());
  await composer.press("Enter");
  await composer.type("tw");
  await React.act(async () => composer.editor.blur());
  assert.equal(composer.value(), "");
  assert.equal(composer.drafts.at(-1), "");
  await React.act(async () => composer.editor.focus());
  await composer.press("Enter");
  await composer.unmount();
  assert.deepEqual({ ran: composer.ran, sent: composer.sent }, { ran: [], sent: [] });
});

void test("the toast for a hidden command isolates the command name", async () => {
  const composer = await mount("/thinking high", false);
  await composer.press("Enter");
  await React.act(async () => new Promise((resolve) => setTimeout(resolve, 50)));
  // Without the isolates, a right-to-left toast shows "thinking/".
  assert.match(document.body.textContent ?? "", /\u2066\/thinking\u2069/);
  await composer.unmount();
});

void test("a click inside the menu does not blur the editor", async () => {
  const composer = await mount("/", false);
  await React.act(async () => composer.editor.focus());
  const down = new dom.window.MouseEvent("mousedown", { bubbles: true, cancelable: true });
  listbox()!.firstElementChild!.dispatchEvent(down);
  assert.equal(down.defaultPrevented, true);
  await composer.unmount();
});

void test("Shift+Tab leaves the menu and does not complete the command", async () => {
  const composer = await mount("/ne", false);
  await React.act(async () => composer.editor.focus());
  await composer.press("Tab", { shiftKey: true });
  assert.deepEqual(composer.drafts, []);
  await composer.press("Tab");
  assert.deepEqual(composer.drafts, ["/new"]);
  await composer.unmount();
});

void test("a slash typed again after Escape shows the menu again", async () => {
  const composer = await mount("/", false);
  await React.act(async () => composer.editor.focus());
  await composer.press("Escape");
  assert.equal(listbox(), null);
  await composer.type("");
  await composer.type("/");
  assert.ok(listbox());
  await composer.unmount();
});

void test("a slash typed after a command runs shows the menu again", async () => {
  const composer = await mount("/new", false);
  await React.act(async () => composer.editor.focus());
  await composer.press("Escape");
  assert.equal(listbox(), null);
  await composer.press("Enter");
  assert.deepEqual(composer.ran, ["new:"]);
  await composer.type("/new");
  assert.ok(listbox());
  await composer.unmount();
});

void test("a completed command shows as a token, and plain text shows no token", async () => {
  const composer = await mount("", false);
  await React.act(async () => composer.editor.focus());
  await composer.type("/na");
  assert.equal(document.querySelector(".bg-primary\\/15"), null);
  await composer.press("Tab");
  const token = document.querySelector(".bg-primary\\/15");
  assert.equal(token?.textContent, "/name");
  // The same tinted token as a picked skill.
  assert.match(token?.className ?? "", /bg-primary\/15 text-foreground/);
  await composer.type("/usr/bin is a path");

  await composer.unmount();
});

void test("a known $skill shows the book icon in place of the $, and the text keeps $name", async () => {
  const composer = await mount("", false, undefined, undefined, {
    skills: [{ name: "review", description: "Review the diff" }],
  });
  await composer.type("run $review and $other");
  assert.equal(document.querySelectorAll("[data-skill-icon] svg").length, 1);
  const name = [...document.querySelectorAll(".bg-primary\\/15")].map((el) => el.textContent);
  assert.deepEqual(name, ["", "review"]);
  assert.equal(composer.value(), "run $review and $other");
  await composer.unmount();
});

// The backend test reads the same cases: a name shows as a token exactly when its skill loads.
void test("the draft shows a token for each skill that the backend loads, and no other", async () => {
  const { names, cases } = JSON.parse(
    readFileSync(
      join(
        import.meta.dirname,
        "../../../../../backend/core/service_gateway/tests/skill_mention_cases.json",
      ),
      "utf8",
    ),
  ) as { names: string[]; cases: Array<{ message: string; found: string[] }> };
  const skills = names.map((name) => ({ name, description: "" }));
  for (const { message, found } of cases) {
    const composer = await mount(message, false, undefined, undefined, { skills });
    const shown = [...document.querySelectorAll<HTMLElement>("[data-skill-icon]")].map(
      (el) => el.dataset.skillName,
    );
    await composer.unmount();
    assert.deepEqual([...new Set(shown)], found, message);
  }
});

void test("an indented draft line shows a token only when the sent message has no code there", async () => {
  const skills = [{ name: "deploy", description: "" }];
  for (const [message, tokens] of [
    // The send trims the message, so its first line is no code.
    ["    $deploy", 1],
    // A line right after text goes on with that text.
    ["text\n    $deploy", 1],
    ["text\n\n\t$deploy", 0],
    ["text\n\n    $deploy\n    $deploy\n$deploy", 1],
  ] as const) {
    const composer = await mount(message, false, undefined, undefined, { skills });
    const shown = document.querySelectorAll("[data-skill-icon]").length;
    await composer.unmount();
    assert.equal(shown, tokens, message);
  }
});

void test("an @word shows as a token only in a chat with file mentions", async () => {
  // The side chat has no file mentions, so "@alice" stays plain text.
  const plain = await mount("", false);
  await plain.type("ask @alice");
  assert.equal(document.querySelector(".bg-primary\\/15"), null);
  // A slash token paints the draft, and the @word after it stays plain.
  await plain.type("/name @alice");
  assert.deepEqual(
    [...document.querySelectorAll(".bg-primary\\/15")].map((el) => el.textContent),
    ["/name"],
  );
  await plain.unmount();

  const files = await mount("", false, undefined, ["src/a.py"]);
  await files.type("ask @src/a.py");
  assert.deepEqual(
    [...document.querySelectorAll(".text-primary")].map((el) => el.textContent),
    ["@src/a.py"],
  );
  await files.unmount();
});

void test("the @file menu picks a file with Enter and with Tab", async () => {
  const files = ["src/app.py", "src/lib/util.py", "README.md"];
  const composer = await mount("", false, undefined, files);
  await React.act(async () => composer.editor.focus());
  await composer.type("see @ut");
  assert.equal(listbox()?.getAttribute("aria-label"), "Files");
  assert.deepEqual(
    [...document.querySelectorAll('[role="option"]')].map((o) => o.textContent),
    ["util.pysrc/lib"],
  );
  await composer.press("Enter");
  assert.equal(composer.value(), "see @src/lib/util.py ");
  assert.equal(listbox(), null, "the pick closes the menu");
  assert.deepEqual(composer.sent, [], "Enter picks the file and does not send");

  await composer.type("see @src/lib/util.py and @app");
  await composer.press("Tab");
  assert.equal(composer.value(), "see @src/lib/util.py and @src/app.py ");
  assert.deepEqual(composer.sent, []);
  await composer.unmount();
});

void test("a reply without mid-turn input locks the draft, so the token does not show", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      <LocaleProvider initialLocale="en">
        <UserPrefsProvider>
          <Composer
            value="/new"
            onChange={() => {}}
            onSubmit={() => {}}
            onStop={() => {}}
            streaming
            slash={{ commands, run: () => {} }}
          />
        </UserPrefsProvider>
      </LocaleProvider>,
    );
  });
  const shown = document.querySelector(".bg-primary\\/15");
  await React.act(async () => root.unmount());
  container.remove();
  assert.equal(shown, null);
});

void test("the no-match status sits outside the listbox and is always mounted", async () => {
  const composer = await mount("/mo", false);
  await React.act(async () => composer.editor.focus());
  await composer.press("Enter");
  const before = document.querySelector('p[role="status"]');
  const beforeText = before?.textContent ?? null;
  await composer.type("zzz");
  const status = document.querySelector('p[role="status"]');
  const inListbox = !!status?.closest('[role="listbox"]');
  const text = status?.textContent ?? "";
  const same = before === status;
  await composer.unmount();
  assert.equal(beforeText, "");
  assert.equal(same, true);
  assert.equal(inListbox, false);
  assert.match(text, /\S/);
});

void test("an open picker closes and clears its text when its command loses its options", async () => {
  const composer = await mount("/mo", false);
  await React.act(async () => composer.editor.focus());
  await composer.press("Enter");
  liveCommands = commands.map((c) => (c.name === "model" ? { ...c, options: undefined } : c));
  try {
    await composer.type("tw");
  } finally {
    liveCommands = commands;
  }
  const value = composer.value();
  const last = composer.drafts.at(-1);
  const options = document.querySelectorAll('[role="option"]').length;
  await composer.unmount();
  assert.equal(value, "");
  assert.equal(last, "");
  assert.equal(options, 0);
});

void test("an open picker closes and clears its text when its command goes hidden", async () => {
  const composer = await mount("/mo", false);
  await React.act(async () => composer.editor.focus());
  await composer.press("Enter");
  liveCommands = commands.map((c) => (c.name === "model" ? { ...c, hidden: true } : c));
  try {
    await composer.type("tw");
  } finally {
    liveCommands = commands;
  }
  const value = composer.value();
  const options = document.querySelectorAll('[role="option"]').length;
  await composer.unmount();
  assert.equal(value, "");
  assert.equal(options, 0);
});

void test("a command typed as a picker's filter gets no token", async () => {
  const composer = await mount("/mo", false);
  await React.act(async () => composer.editor.focus());
  await composer.press("Enter");
  await composer.type("/new");
  const token = !!document.querySelector(".bg-primary\\/15");
  await composer.unmount();
  assert.equal(token, false);
});

void test("a command that sets the draft as it runs keeps that draft", async () => {
  // A /fork at the first message restores that message into the draft at once.
  onRun = (setDraft) => setDraft("the restored message");
  const composer = await mount("/name Release notes", false);
  await composer.press("Enter");
  onRun = null;
  assert.deepEqual(composer.ran, ["name:Release notes"]);
  assert.equal(composer.value(), "the restored message");
  await composer.unmount();
});

void test("a draft set from outside shows in the editor", async () => {
  // A fork can put a long message back later, with no input event.
  let setDraft: ((text: string) => void) | null = null;
  onRun = (set) => {
    setDraft = set;
  };
  const composer = await mount("/name Release notes", false);
  await composer.press("Enter");
  onRun = null;
  await React.act(async () => {
    setDraft?.("line one\nline two\nline three");
  });
  const value = composer.value();
  await React.act(async () => {
    setDraft?.("");
  });
  const cleared = composer.value();
  await composer.unmount();
  assert.equal(value, "line one\nline two\nline three");
  assert.equal(cleared, "");
});

void test("a long draft scrolls inside the editor, not the page", async () => {
  const composer = await mount("", false);
  const cls = composer.editor.className;
  await composer.unmount();
  assert.match(cls, /\bmax-h-\[calc\(max\(1lh,round\(down,25dvh,1lh\)\)_\+_22px\)\]/);
  assert.match(cls, /\boverflow-y-auto\b/);
});

void test("a Send the host refuses keeps the draft (SKY-780)", async () => {
  // The panel refuses a Send while a dataset stages, and keeps the draft.
  const composer = await mount("line one\nline two\nline three", false);
  await composer.press("Enter");
  const value = composer.value();
  const sent = [...composer.sent];
  await composer.unmount();
  assert.deepEqual(sent, ["submit"]);
  assert.equal(value, "line one\nline two\nline three");
});

// Opens the /model picker and types a filter into it.
async function openPicker(
  filter: string,
  suggest?: React.ComponentProps<typeof Composer>["suggest"],
) {
  const composer = await mount("/mo", false, suggest);
  await React.act(async () => composer.editor.focus());
  await composer.press("Enter");
  if (filter) await composer.type(filter);
  return composer;
}

void test("a long paste in a picker closes it and drops the filter text", async () => {
  const composer = await openPicker("tw");
  const pasted = "x".repeat(5000);
  const paste = new dom.window.Event("paste", { bubbles: true, cancelable: true });
  Object.defineProperty(paste, "clipboardData", {
    value: { getData: () => pasted, files: [] },
  });
  await React.act(async () => {
    composer.editor.dispatchEvent(paste);
  });
  const last = composer.drafts.at(-1) ?? "";
  const options = document.querySelectorAll('[role="option"]').length;
  await composer.unmount();
  assert.equal(paste.defaultPrevented, true);
  assert.doesNotMatch(last, /tw/);
  assert.ok(last.includes(pasted));
  assert.equal(options, 0);
});

void test("a file paste in a picker closes it and drops the filter text", async () => {
  const composer = await openPicker("tw");
  const file = new dom.window.File(["a,b\n1,2\n"], "data.csv", { type: "text/csv" });
  const paste = new dom.window.Event("paste", { bubbles: true, cancelable: true });
  Object.defineProperty(paste, "clipboardData", {
    value: { getData: () => "", files: [file] },
  });
  await React.act(async () => {
    composer.editor.dispatchEvent(paste);
  });
  const value = composer.value();
  const last = composer.drafts.at(-1) ?? "";
  const options = document.querySelectorAll('[role="option"]').length;
  await composer.unmount();
  assert.equal(paste.defaultPrevented, true);
  assert.equal(value, "");
  assert.doesNotMatch(last, /tw/);
  assert.equal(options, 0);
  assert.deepEqual(composer.ran, []);
});

void test("a picker's empty filter shows no next-message suggestion", async () => {
  const messages = [
    { role: "user" as const, content: "hi" },
    { role: "assistant" as const, content: "hello" },
  ];
  saveSuggestion(localStorage, "chat-1", {
    signature: suggestSignature(messages),
    text: "Run the tests",
    dismissed: false,
  });
  const suggest = { messages, chatId: "chat-1", fetcher: () => new Promise<string>(() => {}) };
  const empty = await mount("", false, suggest);
  const shown = empty.editor.hasAttribute("aria-describedby");
  await empty.unmount();
  assert.ok(shown, "the saved suggestion shows in an empty composer");

  const composer = await openPicker("", suggest);
  const ghost = composer.editor.hasAttribute("aria-describedby");
  await composer.unmount();
  localStorage.clear();
  assert.equal(ghost, false);
});

void test("Escape in a picker closes it and clears the filter", async () => {
  const composer = await openPicker("tw");
  await composer.press("Escape");
  const value = composer.value();
  const options = document.querySelectorAll('[role="option"]').length;
  await composer.unmount();
  assert.equal(value, "");
  assert.equal(options, 0);
  assert.deepEqual(composer.ran, []);
});

void test("Backspace on an empty picker filter closes the picker", async () => {
  const composer = await openPicker("");
  assert.equal(document.querySelectorAll('[role="option"]').length, 2);
  await composer.press("Backspace");
  const options = document.querySelectorAll('[role="option"]').length;
  await composer.unmount();
  assert.equal(options, 0);
  assert.deepEqual(composer.ran, []);
});

void test("Backspace on a picker filter with text keeps the picker open", async () => {
  const composer = await openPicker("tw");
  await composer.press("Backspace");
  const options = document.querySelectorAll('[role="option"]').length;
  await composer.unmount();
  assert.ok(options > 0);
});

void test("Tab in a picker runs the highlighted option", async () => {
  const composer = await openPicker("");
  await composer.press("ArrowDown");
  await composer.press("Tab");
  await composer.unmount();
  assert.deepEqual(composer.ran, ["model:a/two"]);
});

void test("Tab in a labels-only menu runs the row and never writes its hidden value", async () => {
  liveCommands = [
    ...commands,
    {
      name: "fork",
      argHint: "<message>",
      description: "Fork",
      labelsOnly: true,
      options: [
        { value: "7", label: "Fix the login bug" },
        { value: "2", label: "Run 7 tests" },
      ],
    },
  ];
  try {
    const composer = await mount("/fork fix", false);
    await React.act(async () => composer.editor.focus());
    const rows = document.querySelectorAll('[role="option"]').length;
    await composer.press("Tab");
    await composer.unmount();
    assert.equal(rows, 1);
    assert.deepEqual(composer.ran, ["fork:7"]);
    assert.ok(!composer.drafts.includes("/fork 7"));
  } finally {
    liveCommands = commands;
  }
});

const forkWith = (options: SlashOption[]): SlashCommand => ({
  name: "fork",
  argHint: "<message>",
  description: "Fork",
  labelsOnly: true,
  options,
});

async function typedFork(options: SlashOption[], steps: (composer: Mounted) => Promise<void>) {
  liveCommands = [...commands, forkWith(options)];
  try {
    const composer = await mount("/fork 2", false);
    await React.act(async () => composer.editor.focus());
    await steps(composer);
    await composer.unmount();
    return composer.ran;
  } finally {
    liveCommands = commands;
  }
}

const clickSend = async (composer: Mounted) => {
  const send = document.querySelector<HTMLButtonElement>('button[type="submit"]')!;
  await React.act(async () => {
    composer.editor.blur();
    send.click();
  });
};

// "2" is the hidden value of the "hello" row, and no label has a 2.
const hiddenTwo = [
  { value: "4", label: "Fix the login bug" },
  { value: "2", label: "hello" },
];

void test("a typed hidden value does not fork after Escape and Enter", async () => {
  const ran = await typedFork(hiddenTwo, async (composer) => {
    await composer.press("Escape");
    await composer.press("Enter");
  });
  assert.deepEqual(ran, ["fork:none"]);
});

void test("a typed hidden value does not fork on a Send click", async () => {
  assert.deepEqual(await typedFork(hiddenTwo, clickSend), ["fork:none"]);
});

void test("a /fork row is not a checkbox, and a /model row says which model is current", async () => {
  const checks = () =>
    [...document.querySelectorAll('[role="option"]')].map((o) => o.getAttribute("aria-checked"));
  let fork: Array<string | null> = [];
  await typedFork([{ value: "1", label: "Add 2 tests" }], async () => {
    fork = checks();
  });
  liveCommands = commands.map((c) => (c.name === "model" ? { ...c, current: "a/one" } : c));
  try {
    const composer = await mount("/model ", false);
    await React.act(async () => composer.editor.focus());
    const model = checks();
    await composer.unmount();
    assert.deepEqual(fork, [null]);
    assert.deepEqual(model, ["true", "false"]);
  } finally {
    liveCommands = commands;
  }
});

void test("Enter and Send fork at the same row when a label equals another row's value", async () => {
  const options = [
    { value: "4", label: "2" },
    { value: "2", label: "hello" },
  ];
  const enter = await typedFork(options, (composer) => composer.press("Enter"));
  const send = await typedFork(options, clickSend);
  assert.deepEqual(enter, ["fork:4"]);
  assert.deepEqual(send, ["fork:4"]);
});

void test("a pick in a labels-only menu forks at its own row when two rows share a label", async () => {
  liveCommands = [
    ...commands,
    forkWith([
      { value: "5", label: "hi" },
      { value: "1", label: "hi" },
    ]),
  ];
  try {
    const composer = await mount("/fork hi", false);
    await React.act(async () => composer.editor.focus());
    await composer.press("ArrowDown");
    await composer.press("Enter");
    await composer.unmount();
    assert.deepEqual(composer.ran, ["fork:1"]);
  } finally {
    liveCommands = commands;
  }
});

void test("Enter on a labels-only command with no matching label runs nothing", async () => {
  liveCommands = [
    ...commands,
    {
      name: "fork",
      argHint: "<message>",
      description: "Fork",
      labelsOnly: true,
      options: [{ value: "2", label: "Fix the login bug" }],
    },
  ];
  try {
    // "2" is a hidden value but no label, so it must not fork at message 2.
    const composer = await mount("/fork 2", false);
    await React.act(async () => composer.editor.focus());
    const rows = document.querySelectorAll('[role="option"]').length;
    await composer.press("Enter");
    await composer.unmount();
    assert.equal(rows, 0);
    assert.deepEqual(composer.ran, []);
  } finally {
    liveCommands = commands;
  }
});

void test("the composer's image tile opens one viewer that pages to the draft PDF's original (SKY-736)", async () => {
  const scan = attachedFile("scan.pdf", "Page 1\nHello");
  const draft = joinPastes({ text: "", pastes: [], files: [scan] });
  const composer = await mount(draft, false, undefined, undefined, {
    media: {
      items: [{ id: "m-1", name: "photo.png", kind: "image", url: "https://example.test/1.png" }],
      onRemove: () => {},
    },
    originals: [
      { id: "o-1", name: "scan.pdf", kind: "document", url: "blob:local-scan", card: scan.id },
    ],
  });
  const open = document.querySelector<HTMLElement>('button[aria-label="Open photo.png"]');
  assert.ok(open, "the image tile");
  await React.act(async () => open.click());
  const box = document.querySelector('[role="dialog"]')!;
  assert.equal(box.querySelector('[role="status"]')?.textContent, "1 of 2");
  const next = box.querySelector<HTMLElement>('button[aria-label="Next"]');
  assert.ok(next, "the viewer pages");
  await React.act(async () => next.click());
  await React.act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));
  assert.equal(box.querySelector('[role="status"]')?.textContent, "2 of 2");
  assert.equal(
    box.querySelector("iframe[data-original-file='pdf']")?.getAttribute("src"),
    "blob:local-scan",
  );
  assert.equal(document.querySelectorAll('[role="dialog"]').length, 1, "one viewer");
  await composer.unmount();
});

void test("each attached file's original gets the id of its own draft card (SKY-782)", async () => {
  const got: Array<{ file: File; card: string }> = [];
  const composer = await mount("", false, undefined, undefined, {
    onOriginalFiles: (files) => void got.push(...files),
  });
  try {
    const big = new NodeFile(["x"], "big.pdf", { type: "application/pdf" });
    Object.defineProperty(big, "size", { value: 20 * 1024 * 1024 + 1 });
    const files = [
      new NodeFile(["a"], "a.pdf", { type: "application/pdf" }),
      new NodeFile(["b"], "tool.exe"),
      big,
      new NodeFile(["a,b\n"], "a.pdf", { type: "application/pdf" }),
    ];
    const paste = new dom.window.Event("paste", { bubbles: true, cancelable: true });
    Object.defineProperty(paste, "clipboardData", { value: { getData: () => "", files } });
    await React.act(async () => {
      composer.editor.dispatchEvent(paste);
    });
    const cards = splitPastes(composer.drafts.at(-1) ?? "").files;
    assert.deepEqual(
      cards.map((c) => c.name),
      ["a.pdf", "tool.exe", "a.pdf"],
    );
    // A too large file has no card, so it gets no original.
    assert.deepEqual(
      got.map((g) => [g.file, g.card]),
      [
        [files[0], cards[0]!.id],
        [files[1], cards[1]!.id],
        [files[3], cards[2]!.id],
      ],
    );
    assert.equal(new Set(cards.map((c) => c.id)).size, 3);
  } finally {
    await composer.unmount();
  }
});

const TAG_MODELS = [
  { value: "claude-code/opus", name: "Opus 5.5", source: "Claude Code", label: "Opus 5.5 · Claude Code" },
  { value: "codex-cli/gpt", name: "GPT-6", source: "Codex", label: "GPT-6 · Codex" },
];

const EFFORT_MODELS = [
  { ...TAG_MODELS[0]!, efforts: ["low", "medium", "high"], defaultEffort: "medium" },
  TAG_MODELS[1]!,
];
const options = () => [...document.querySelectorAll<HTMLElement>('[role="option"]')];
const optionTexts = () => options().map((row) => row.textContent);
const selectedOption = () =>
  options().find((row) => row.getAttribute("aria-selected") === "true")?.textContent;
const slider = () => document.querySelector<HTMLElement>('[role="slider"]');
/** The level that the effort slider shows, or null when the slider is closed. */
const shownLevel = () => slider()?.getAttribute("aria-valuetext")?.split(",")[0] ?? null;
/** Send one pointer event to the slider at a part of its length, counted from the left. */
async function pointer(type: string, at: number, pointerType = "mouse") {
  const track = slider()!;
  track.setPointerCapture = () => {};
  track.getBoundingClientRect = () => ({ left: 0, right: 214, width: 214 }) as DOMRect;
  const event = new dom.window.MouseEvent(type, { bubbles: true, cancelable: true, clientX: 7 + at * 200 });
  Object.assign(event, { pointerId: 1, pointerType });
  await React.act(async () => void track.dispatchEvent(event));
}
const tagPieces = (root: ParentNode = document) =>
  [...root.querySelectorAll<HTMLElement>("[data-skill-at^='model-']:not([data-model-icon])")].map(
    (piece) => piece.textContent,
  );
/** The records of the names in a text, as the composer gave them when the user made the tags. */
const recordsOf = (text: string, models: readonly TaggableModel[]) =>
  tagRecords(modelTokens(text, models));
async function caretAt(composer: Mounted, at: number) {
  await React.act(async () => {
    const view = composer.editor.pmView;
    view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, at)));
  });
}

void test("a tag keeps its host when that host leaves the list", async () => {
  const other = { ...TAG_MODELS[0]!, value: "copilot/opus", source: "Copilot", label: "Opus 5.5 · Copilot" };
  const modelTags = recordsOf("ask @Opus 5.5 ", TAG_MODELS);
  const composer = await mount("ask @Opus 5.5 ", false, undefined, undefined, {
    models: [other],
    modelTags,
  });
  await React.act(async () => composer.editor.focus());
  assert.deepEqual(tagPieces(), ["Opus 5.5"]);
  await caretAt(composer, composer.editor.pmView.state.doc.content.size - 1);
  await composer.keys(" or @op");
  assert.equal(options().length, 1, "the menu does not list the model that left");
  await composer.press("Enter");
  assert.deepEqual(
    composer.tags().map(({ value, at }) => [value, at?.length]),
    [
      ["claude-code/opus", 1],
      ["copilot/opus", 1],
    ],
  );
  await composer.unmount();
});

void test("a model without effort levels is tagged at once, as text with its logo", async () => {
  const composer = await mount("", false, undefined, ["src/gpt.py"], { models: EFFORT_MODELS });
  await React.act(async () => composer.editor.focus());
  await composer.type("ask @gp");
  const list = document.querySelector('[aria-label="Models, skills and files"]');
  assert.equal(list?.querySelectorAll('[role="option"]').length, 2, "the model and the file match");
  await composer.press("Enter");
  assert.equal(composer.value(), "ask @GPT-6 ");
  assert.equal(listbox(), null, "there is no second step");
  assert.deepEqual(tagPieces(), ["GPT-6"], "the token starts at the name; the @ is hidden");
  assert.match(
    composer.editor.querySelector("[data-skill-at='model-0']:not([data-model-icon])")!.className,
    /bg-primary\/15 text-foreground/,
    "the skill token's own look",
  );
  // The logo's package loads on the first tag.
  for (let i = 0; i < 100 && !composer.editor.querySelector("[data-model-icon] svg"); i++)
    await React.act(() => new Promise<void>((resolve) => setTimeout(resolve, 100)));
  const logo = composer.editor.querySelector("[data-model-icon]");
  assert.ok(logo?.querySelector("svg"), "the provider's logo");
  assert.deepEqual(
    [...(logo?.nextElementSibling?.children ?? [])].map((piece) => piece.textContent),
    ["@", "GPT-6"],
  );
  assert.deepEqual(composer.sent, []);
  await composer.unmount();
});

void test("a model with effort levels asks for the level; Enter twice takes the default", async () => {
  const composer = await mount("", false, undefined, undefined, { models: EFFORT_MODELS });
  await React.act(async () => composer.editor.focus());
  await composer.type("ask @op");
  await composer.press("Enter");
  assert.equal(composer.value(), "ask @op", "the first step changes no text");
  assert.equal(listbox(), null, "the slider replaces the list");
  assert.equal(shownLevel(), "Medium");
  assert.equal(slider()!.getAttribute("aria-valuemax"), "2", "a known default needs no stop of its own");
  assert.ok(composer.editor.contains(document.activeElement), "focus stays in the editor");
  const heard = () =>
    [...document.querySelectorAll('[role="status"]')].map((el) => el.textContent).join("");
  assert.match(heard(), /Opus 5\.5.*Medium/);
  await composer.press("ArrowRight");
  assert.match(heard(), /Opus 5\.5.*High/);
  await composer.press("ArrowLeft");
  assert.equal(composer.value(), "ask @op", "the arrows change no text");
  await composer.press("Enter");
  assert.equal(composer.value(), "ask @Opus 5.5\u00a0Medium ");
  assert.equal(slider(), null);
  assert.deepEqual(tagPieces(), ["Opus 5.5", "\u00a0Medium"]);

  await composer.type("ask @op");
  await composer.press("Enter");
  await composer.press("ArrowUp");
  await composer.press("Tab");
  assert.equal(composer.value(), "ask @Opus 5.5\u00a0High ");
  assert.deepEqual(composer.sent, []);
  await composer.unmount();
});

void test("a model whose default level is unknown first offers a tag without a level", async () => {
  const [opus] = EFFORT_MODELS;
  const composer = await mount("", false, undefined, undefined, {
    models: [{ ...opus!, defaultEffort: undefined }],
  });
  await React.act(async () => composer.editor.focus());
  await composer.type("@op");
  await composer.press("Enter");
  assert.equal(shownLevel(), "Default");
  assert.equal(slider()!.getAttribute("aria-valuemax"), "3");
  await composer.press("Enter");
  assert.equal(composer.value(), "@Opus 5.5 ");
  await composer.unmount();
});

void test("Escape from the effort step shows the menu on the same model", async () => {
  const models = ["Ada", "Bea", "Cleo"].map((name) => ({
    value: `skynet/${name}`,
    name,
    source: name,
    label: name,
    efforts: ["low", "high"],
  }));
  const composer = await mount("", false, undefined, undefined, { models });
  await React.act(async () => composer.editor.focus());
  await composer.type("@");
  await composer.press("ArrowDown");
  await composer.press("Enter");
  assert.equal(document.querySelector('[role="option"]'), null);
  await composer.press("Escape");
  assert.match(lit()!, /Bea/);
  await composer.unmount();
});

void test("Escape, Backspace and Back return from the effort step to the models", async () => {
  const composer = await mount("", false, undefined, undefined, { models: EFFORT_MODELS });
  await React.act(async () => composer.editor.focus());
  await composer.type("ask @op");
  const back = async () =>
    React.act(async () =>
      document.querySelector<HTMLElement>('button[aria-label="Back"]')!.click(),
    );
  for (const leave of [() => composer.press("Escape"), () => composer.press("Backspace"), back]) {
    await composer.press("Enter");
    assert.equal(shownLevel(), "Medium");
    await leave();
    assert.equal(slider(), null);
    assert.equal(options().length, 1, "the model list is open again");
    assert.match(optionTexts()[0]!, /^Opus 5\.5/);
    assert.equal(composer.value(), "ask @op");
  }
  await composer.unmount();
});

void test("a click on a tag, or Alt+ArrowDown in it, changes its effort", async () => {
  const composer = await mount("", false, undefined, undefined, { models: EFFORT_MODELS });
  await React.act(async () => composer.editor.focus());
  await composer.keys("ask @Opus 5.5\u00a0High now");
  assert.equal(slider(), null);
  const click = async () =>
    React.act(async () =>
      composer.editor.querySelector<HTMLElement>("[data-skill-at='model-0']")!.click(),
    );
  await click();
  assert.equal(shownLevel(), "High", "the slider opens on the tag's own level");
  await click();
  assert.equal(slider(), null, "a second click closes it");
  await click();
  await composer.press("ArrowLeft");
  await composer.press("Escape");
  assert.equal(composer.value(), "ask @Opus 5.5\u00a0High now", "Escape leaves the tag");
  await click();
  await pointer("pointerdown", 0);
  await pointer("pointerup", 0);
  assert.equal(composer.value(), "ask @Opus 5.5\u00a0Low now");

  await caretAt(composer, 8);
  await composer.press("ArrowDown", { altKey: true });
  assert.equal(shownLevel(), "Low");
  await composer.press("ArrowUp");
  await composer.press("Enter");
  assert.equal(composer.value(), "ask @Opus 5.5\u00a0Medium now");
  assert.deepEqual(composer.sent, []);
  await composer.unmount();
});

void test("only the release of the slider adds the tag, also on the level that it shows", async () => {
  const composer = await mount("", false, undefined, undefined, { models: EFFORT_MODELS });
  await React.act(async () => composer.editor.focus());
  await composer.type("ask @op");
  await composer.press("Enter");
  await pointer("pointermove", 1);
  await pointer("pointerdown", 0);
  await pointer("pointermove", 1);
  assert.equal(shownLevel(), "High", "a drag shows the level");
  assert.equal(composer.value(), "ask @op", "a drag adds nothing");
  await pointer("pointercancel", 1);
  await pointer("pointerup", 1);
  assert.equal(composer.value(), "ask @op", "a cancelled drag adds nothing");
  await pointer("pointerdown", 0.5, "touch");
  await pointer("pointermove", 1, "touch");
  const track = slider()!;
  await pointer("pointerup", 1, "touch");
  assert.equal(composer.value(), "ask @Opus 5.5\u00a0High ");
  const after = new dom.window.Event("touchend", { cancelable: true });
  track.dispatchEvent(after);
  assert.ok(after.defaultPrevented, "a touch presses nothing under the closed slider");

  await composer.type("ask @op");
  await composer.press("Enter");
  await pointer("pointerdown", 0.5);
  await pointer("pointerup", 0.5);
  assert.equal(composer.value(), "ask @Opus 5.5\u00a0Medium ", "one click takes the default");
  assert.deepEqual(
    composer.tags().map(({ effort }) => effort),
    ["medium"],
  );
  await composer.unmount();
});

void test("in a right-to-left page the slider and its arrow keys go the other way", async () => {
  document.documentElement.dir = "rtl";
  const style = document.head.appendChild(document.createElement("style"));
  style.textContent = '[dir="rtl"] * { direction: rtl }';
  try {
    const composer = await mount("", false, undefined, undefined, { models: EFFORT_MODELS });
    await React.act(async () => composer.editor.focus());
    await composer.type("@op");
    await composer.press("Enter");
    await composer.press("ArrowLeft");
    assert.equal(shownLevel(), "High");
    await composer.press("ArrowRight");
    assert.equal(shownLevel(), "Medium");
    await pointer("pointerdown", 1);
    await pointer("pointerup", 1);
    assert.equal(composer.value(), "@Opus 5.5\u00a0Low ");
    await composer.unmount();
  } finally {
    style.remove();
    document.documentElement.dir = "ltr";
  }
});

void test("Backspace after a tag's effort removes the whole word; undo brings it back", async () => {
  const composer = await mount("ask @Opus 5.5\u00a0High", false, undefined, undefined, {
    models: EFFORT_MODELS,
    modelTags: recordsOf("ask @Opus 5.5\u00a0High", EFFORT_MODELS),
  });
  await React.act(async () => composer.editor.focus());
  await caretAt(composer, composer.editor.pmView.state.doc.content.size - 1);
  await composer.press("Backspace");
  assert.equal(composer.value(), "ask @Opus 5.5");
  assert.deepEqual(tagPieces(), ["Opus 5.5"]);
  await React.act(async () => {
    undo(composer.editor.pmView.state, composer.editor.pmView.dispatch);
  });
  assert.deepEqual(tagPieces(), ["Opus 5.5", "\u00a0High"]);
  await composer.unmount();
});

async function paste(composer: Pick<Mounted, "editor">, text: string) {
  const event = new dom.window.Event("paste", { bubbles: true, cancelable: true });
  Object.defineProperty(event, "clipboardData", {
    value: { getData: (type: string) => (type === "text/plain" ? text : ""), files: [] },
  });
  await React.act(async () => {
    composer.editor.dispatchEvent(event);
  });
}

void test("a copied tag pastes as plain text, also with its HTML", async () => {
  const text = "@Opus 5.5\u00a0High";
  const composer = await mount(text, false, undefined, undefined, {
    models: EFFORT_MODELS,
    modelTags: recordsOf(text, EFFORT_MODELS),
  });
  assert.deepEqual(tagPieces(), ["Opus 5.5", "\u00a0High"]);
  const view = composer.editor.pmView;
  const copied = view.serializeForClipboard(view.state.doc.slice(0, view.state.doc.content.size));
  assert.equal(copied.text, text);
  for (const pasteIt of [
    () => view.pasteText(copied.text, new dom.window.Event("paste") as unknown as ClipboardEvent),
    () =>
      view.pasteHTML(
        copied.dom.innerHTML,
        new dom.window.Event("paste") as unknown as ClipboardEvent,
      ),
  ]) {
    await composer.set("");
    await React.act(async () => void pasteIt());
    assert.match(composer.editor.textContent ?? "", /@Opus 5\.5/);
    assert.deepEqual(tagPieces(), []);
    assert.deepEqual(composer.tags(), []);
  }
  await composer.unmount();
});

const ANSWERS =
  `User has answered your questions: "Ask @Opus 5.5 or @GPT-6?"="@Opus 5.5". ` +
  "You can now continue with the user's answers in mind.";

void test("the answers in a draft show no tag; what the user types after them does", async () => {
  const composer = await mount(`${ANSWERS} `, false, undefined, undefined, { models: TAG_MODELS });
  await React.act(async () => composer.editor.focus());
  assert.deepEqual(tagPieces(), []);
  await caretAt(composer, composer.editor.pmView.state.doc.content.size - 1);
  await composer.keys("ask @GPT-6");
  assert.deepEqual(tagPieces(), ["GPT-6"]);
  assert.deepEqual(
    composer.tags().map(({ value }) => value),
    ["codex-cli/gpt"],
  );
  await composer.unmount();
});

void test("a pick in the @ menu gives the name its host", async () => {
  const copilot = { ...TAG_MODELS[0]!, value: "copilot/opus", source: "Copilot", label: "Opus 5.5 · Copilot" };
  const composer = await mount("", false, undefined, undefined, { models: [copilot] });
  await React.act(async () => composer.editor.focus());
  await composer.type("@op");
  await composer.press("Enter");
  assert.equal(composer.value(), "@Opus 5.5 ");
  assert.deepEqual(composer.tags(), [
    { value: "copilot/opus", label: "Opus 5.5 · Copilot", at: [[0, 9]] },
  ]);
  await composer.unmount();
});

/** The text of the row that shows the highlight. */
const lit = () => document.querySelector('[role="option"][aria-selected="true"]')?.textContent;

void test("new rows of the @ menu keep the highlight, and it goes to the top when its row is gone", async () => {
  const [first, ...others] = ["Ada", "Bea", "Cleo"].map((name) => ({
    value: `skynet/${name}`,
    name,
    source: name,
    label: name,
  }));
  const composer = await mount("", false, undefined, ["a.py", "b.py"], { models: others });
  await React.act(async () => composer.editor.focus());
  await composer.type("@");
  await composer.press("ArrowDown");
  assert.match(lit()!, /Cleo/);
  await composer.models([first!, ...others]);
  assert.match(lit()!, /Cleo/);
  for (const key of ["ArrowDown", "ArrowDown"]) await composer.press(key);
  assert.equal(lit(), "b.py");
  await composer.models(others);
  assert.equal(lit(), "b.py");
  await composer.press("ArrowUp");
  await composer.press("ArrowUp");
  await composer.models([first!]);
  assert.match(lit()!, /Ada/);
  await composer.press("Enter");
  assert.equal(composer.value(), "@Ada ");
  await composer.unmount();
});

void test("a whole name in the @ menu takes the highlight when its row comes late", async () => {
  const [max, mini, opus] = ["Opus Max", "Opus Mini", "Opus"].map((name) => ({
    value: `skynet/${name}`,
    name,
    source: name,
    label: name,
  }));
  const composer = await mount("", false, undefined, undefined, { models: [max!, mini!] });
  await React.act(async () => composer.editor.focus());
  await composer.type("@opus");
  await composer.press("ArrowDown");
  await composer.models([max!, mini!, opus!]);
  assert.match(lit()!, /Opus Mini/);
  await composer.type("");
  await composer.models([max!, mini!]);
  await composer.type("@opus");
  assert.match(lit()!, /Opus Max/);
  await composer.models([max!, mini!, opus!]);
  await composer.press("Enter");
  assert.equal(composer.value(), "@Opus ");
  await composer.unmount();
});

void test("a file name typed in full takes the highlight from an earlier row", async () => {
  const composer = await mount("", false, undefined, ["a.py.md", "src/a.py"]);
  await React.act(async () => composer.editor.focus());
  await composer.type("@a.py");
  assert.equal(document.querySelector('[role="option"]')?.textContent, "a.py.md");
  assert.equal(lit(), "a.pysrc");
  await composer.unmount();
});

void test("new options of an open picker keep the highlight", async () => {
  const model = commands.find((c) => c.name === "model")!;
  const composer = await mount("", false);
  await React.act(async () => composer.editor.focus());
  await composer.type("/mo");
  await composer.press("Enter");
  await composer.press("ArrowDown");
  assert.equal(lit(), "Two");
  liveCommands = [{ ...model, options: [{ value: "a/new", label: "New" }, ...model.options!] }];
  await composer.models([]);
  assert.equal(lit(), "Two");
  await composer.press("Enter");
  liveCommands = commands;
  assert.deepEqual(composer.ran, ["model:a/two"]);
  await composer.unmount();
});

void test("an accepted suggestion makes no tag", async () => {
  const messages = [
    { role: "user" as const, content: "hi" },
    { role: "assistant" as const, content: "hello" },
  ];
  saveSuggestion(localStorage, "chat-tag", {
    signature: suggestSignature(messages),
    text: "Ask @GPT-6 to check",
    dismissed: false,
  });
  const fetcher = () => new Promise<string>(() => {});
  const composer = await mount("", false, { messages, chatId: "chat-tag", fetcher }, undefined, {
    models: TAG_MODELS,
  });
  await React.act(async () => composer.editor.focus());
  await composer.press("Tab");
  assert.match(composer.value(), /^Ask @.?GPT-6 to check/u);
  assert.deepEqual(tagPieces(), []);
  await composer.unmount();
  localStorage.clear();
});

// Each way a text gets into a composer. Only the first two make a tag.
const NAMED = "ask @GPT-6 now";
const SOURCES: Record<string, { start?: string; tags: boolean; put?: (c: Mounted) => Promise<void> }> = {
  typed: { tags: true, put: (c) => c.keys(NAMED) },
  picked: {
    tags: true,
    put: async (c) => {
      await c.keys("ask @gp");
      await c.press("Enter");
      await c.keys("now");
    },
  },
  "own paste": {
    tags: false,
    put: async (c) => {
      const doc = parseMarkdown(NAMED, recordsOf(NAMED, TAG_MODELS));
      const { text } = c.editor.pmView.serializeForClipboard(doc.slice(0, doc.content.size));
      await paste(c, text);
    },
  },
  "foreign paste": { tags: false, put: (c) => paste(c, NAMED) },
  drop: {
    tags: false,
    put: (c) =>
      React.act(async () => {
        const view = c.editor.pmView;
        view.dispatch(view.state.tr.insertText(NAMED).setMeta("uiEvent", "drop"));
      }),
  },
  // A program puts these in a draft or a message, with no record.
  suggestion: { tags: false, put: (c) => c.set(NAMED) },
  "draft reload": { tags: false, start: NAMED },
  "plan button": { tags: false, start: `Do this plan.\n\n${NAMED}` },
  "ui button": { tags: false, start: `${NAMED} please` },
  "question answer": { tags: false, start: ANSWERS },
  "old message": { tags: false, start: `${NAMED}, as before` },
};

/** Undo or redo until nothing is left. */
const runAll = (composer: Mounted, command: typeof undo) =>
  React.act(async () => {
    const view = composer.editor.pmView;
    while (command(view.state, view.dispatch)) continue;
  });

for (const loaded of [true, false])
  for (const [name, source] of Object.entries(SOURCES)) {
    // The menu lists nothing before the models load, so there is nothing to pick.
    if (name === "picked" && !loaded) continue;
    void test(`${name}, models ${loaded ? "loaded" : "not loaded yet"}: ${source.tags ? "a tag" : "plain text"} on every path`, async () => {
      const want = source.tags ? ["GPT-6"] : [];
      const composer = await mount(source.start ?? "", false, undefined, undefined, {
        models: loaded ? TAG_MODELS : [],
      });
      await React.act(async () => composer.editor.focus());
      await source.put?.(composer);
      if (!loaded) {
        assert.deepEqual(tagPieces(), []);
        await composer.models(TAG_MODELS);
      }
      assert.deepEqual(tagPieces(), want, "draft");

      const content = composer.value();
      assert.ok(content.includes("GPT"));
      const modelTags = composer.tags();
      assert.deepEqual(modelTags.map(({ value }) => value), want.length ? ["codex-cli/gpt"] : [], "send");

      if (source.put) {
        await runAll(composer, undo);
        assert.deepEqual(tagPieces(), [], "undo");
        await runAll(composer, redo);
        assert.equal(composer.value(), content);
        assert.deepEqual(tagPieces(), want, "redo");
        assert.deepEqual(composer.tags(), modelTags);
      }
      await composer.set("");
      await React.act(async () => {
        undo(composer.editor.pmView.state, composer.editor.pmView.dispatch);
      });
      assert.deepEqual(tagPieces(), want, "undo after a send");
      assert.deepEqual(composer.tags(), modelTags);
      await composer.unmount();

      const message = { role: "user" as const, content, modelTags };
      const suggest = { messages: [message, { role: "assistant" as const, content: "ok" }] };
      const recall = await mount("", false, suggest, undefined, { models: TAG_MODELS });
      await React.act(async () => recall.editor.focus());
      await recall.press("ArrowUp");
      assert.equal(recall.value(), content);
      assert.deepEqual(tagPieces(), want, "recall");
      assert.deepEqual(recall.tags(), modelTags);
      await recall.unmount();

      const back = sentDraft(message);
      const rewound = await mount(back.draft, false, undefined, undefined, {
        models: TAG_MODELS,
        modelTags: back.tags,
      });
      assert.deepEqual(tagPieces(), want, "rewind");
      await rewound.unmount();

      // A queued message holds text only; the panel makes a draft with a tag wait instead.
      const busy = await mount(content, true, undefined, undefined, {
        models: TAG_MODELS,
        modelTags,
        mediaWaiting: modelTags.length > 0,
      });
      await busy.press("Tab");
      assert.deepEqual(busy.sent, want.length ? [] : [`queue:${content}`], "queue");
      assert.deepEqual(tagPieces(), want);
      await busy.unmount();
    });
  }

// Each change that a program makes, and the tags that the draft must show after it. Only the user's
// own typing or pick changes the tags.
const attach = async (c: Mounted) => {
  const event = new dom.window.Event("paste", { bubbles: true, cancelable: true });
  const files = [new NodeFile(["x"], "notes.zip")];
  Object.defineProperty(event, "clipboardData", { value: { getData: () => "", files } });
  await React.act(async () => c.editor.dispatchEvent(event));
};
const editNth = async (c: Mounted, index: number, text: RegExp) => {
  const button = document.querySelectorAll<HTMLElement>("[aria-label='Edit message']")[index];
  assert.ok(button, "the queued message has an edit button");
  await React.act(async () => button.click());
  assert.match(c.value(), text);
};
const editQueued = (c: Mounted) => editNth(c, 0, /queued/);
const editSecond = (c: Mounted) => editNth(c, 1, /second/);
const QUEUED: Record<string, string> = {
  q1: joinLineComments("queued words", [{ path: "a.ts", line: 3, text: "why" }]),
  q2: "second words",
};
/** The user types the name in a recalled "ask @GPT-6 now", so it is now a tag. */
const retype = async (c: Mounted) => {
  const select = (from: number, to: number) =>
    React.act(async () => {
      const { state, dispatch } = c.editor.pmView;
      dispatch.call(c.editor.pmView, state.tr.setSelection(TextSelection.create(state.doc, from, to)));
    });
  await c.models(TAG_MODELS);
  await select(5, 11);
  await c.keys("@GPT-6");
  await select(1, 1);
  assert.deepEqual(tagPieces(), ["GPT-6"]);
};
const lateList = async (c: Mounted) => {
  await c.keys(NAMED);
  await c.models(TAG_MODELS);
  assert.deepEqual(tagPieces(), ["GPT-6"]);
};
const spacedList = async (c: Mounted) => {
  await c.keys(` ${NAMED}`);
  await c.models(TAG_MODELS);
  assert.deepEqual(tagPieces(), ["GPT-6"]);
};
const MARKS = "\ufdd0 and \ufdd1";
const up = (c: Mounted) => c.press("ArrowUp");
const down = (c: Mounted) => c.press("ArrowDown");
const plain = { role: "user" as const, content: NAMED };
const tagged = { ...plain, modelTags: recordsOf(NAMED, TAG_MODELS) };
const reply = { role: "assistant" as const, content: "ok" };
type Step = (c: Mounted) => Promise<unknown>;
const RULE: Record<string, { messages?: Array<typeof plain | typeof tagged | typeof reply>; steps: Step[]; tags: string[] }> = {
  "a late list, then a file": { steps: [lateList, attach], tags: ["GPT-6"] },
  "a late list, then a queued message": { steps: [lateList, editQueued], tags: ["GPT-6"] },
  "a late list, then an empty list": { steps: [lateList, (c) => c.models([])], tags: ["GPT-6"] },
  "a space first, then two files": { steps: [spacedList, attach, attach], tags: ["GPT-6"] },
  "a space first, then a file and a queued message": {
    steps: [spacedList, attach, editQueued],
    tags: ["GPT-6"],
  },
  "a paste card with mark characters, then more words": {
    steps: [spacedList, (c) => paste(c, "x".repeat(6000) + MARKS), (c) => c.keys("and ")],
    tags: ["GPT-6"],
  },
  "a short paste with mark characters": {
    steps: [lateList, (c) => paste(c, ` ${MARKS} `)],
    tags: ["GPT-6"],
  },
  "two queued messages, the first with a line comment": {
    steps: [lateList, editQueued, editSecond],
    tags: ["GPT-6"],
  },
  "a line comment in the middle, then a file": {
    steps: [spacedList, editQueued, editSecond, attach],
    tags: ["GPT-6"],
  },
  "a tag typed in a recalled message, then up and down": {
    messages: [plain, reply],
    steps: [up, retype, up, down],
    tags: ["GPT-6"],
  },
  "a file, then a late list": { steps: [(c) => c.set(NAMED), attach, (c) => c.models(TAG_MODELS)], tags: [] },
  "recall of a plain message after a tagged one": {
    messages: [tagged, reply, plain, reply],
    steps: [up],
    tags: [],
  },
  "recall of the older tagged one": {
    messages: [tagged, reply, plain, reply],
    steps: [up, up],
    tags: ["GPT-6"],
  },
  "recall of the older plain one": {
    messages: [plain, reply, tagged, reply],
    steps: [up, up],
    tags: [],
  },
  "recall, then back to the newer one": {
    messages: [plain, reply, tagged, reply],
    steps: [up, up, down],
    tags: ["GPT-6"],
  },
  "recall, then back to the own draft": {
    messages: [plain, reply],
    steps: [lateList, (c) => caretAt(c, 1), up, down],
    tags: ["GPT-6"],
  },
  "an email address": {
    steps: [(c) => c.models(TAG_MODELS), (c) => c.keys("mail @GPT-6@example.com now")],
    tags: [],
  },
  "a package path": {
    steps: [(c) => c.models(TAG_MODELS), (c) => c.keys("see @GPT-6@file.ts now")],
    tags: [],
  },
};
for (const [name, { messages, steps, tags }] of Object.entries(RULE))
  void test(`only the user's edit changes the tags: ${name}`, async () => {
    const store = new SteerQueue();
    const midTurn = {
      ...midTurnOf(() => store, store.getSnapshot()),
      queued: Object.entries(QUEUED).map(([id, text]) => ({ id, text })),
      edit: async (id: string) => QUEUED[id]!,
    };
    const composer = await mount("", false, messages && { messages }, undefined, {
      models: [],
      ...(messages ? {} : { midTurn }),
    });
    await React.act(async () => composer.editor.focus());
    for (const step of steps) await step(composer);
    assert.deepEqual(tagPieces(), tags, "shown");
    assert.deepEqual(composer.tags().map(({ value }) => value), tags.map(() => "codex-cli/gpt"), "sent");
    for (const [start, end] of composer.tags().flatMap(({ at }) => at ?? []))
      assert.equal(composer.drafts.at(-1)?.slice(start, end), "@GPT-6", "place");
    await composer.unmount();
  });

for (const noPlanMode of [true, false])
  for (const streaming of [true, false])
    void test(`the tray ${noPlanMode ? "marks" : "does not mark"} a plan message and its button sends it ${streaming ? "after a stop" : "at once"}`, async () => {
      const sent: Array<[string, boolean | undefined]> = [];
      let mode: "plan" | "default" = "plan";
      const store = new SteerQueue();
      store.setSend((text, _extra, _mode, withoutPlan) => {
        sent.push([text as string, withoutPlan]);
        return true;
      }, () => mode);
      store.setBusy(true);
      store.enqueue("plan it");
      mode = "default";
      store.enqueue("change it");
      if (!streaming) {
        store.pause();
        store.setBusy(false);
      }
      const composer = await mount("", streaming, undefined, undefined, {
        noPlanMode,
        midTurn: midTurnOf(() => store, store.getSnapshot()),
        onStop: () => store.setBusy(false),
      });
      const form = composer.editor.closest("form")!;
      const rows = [...form.querySelectorAll("li")].map((row) => row.textContent);
      const mark = noPlanMode ? msg("agent.pending.no_plan_mode") : "";
      assert.deepEqual(rows, [`${mark}plan it`, "change it"]);
      await React.act(async () =>
        form.querySelector<HTMLButtonElement>(`li [aria-label="${msg("agent.pending.steer")}"]`)!.click(),
      );
      assert.deepEqual(sent, [["plan it", noPlanMode]]);
      await composer.unmount();
    });

// The keys that turn each formatting on and off, with Ctrl.
const FORMATS: Record<string, KeyboardEventInit & { key: string }> = {
  bold: { key: "b" },
  italic: { key: "i" },
  strike: { key: "x", shiftKey: true },
};
for (const [name, { key, ...init }] of Object.entries(FORMATS)) {
  const toggle = (c: Mounted) => c.press(key, { ctrlKey: true, ...init });
  const placesOf = (c: Mounted) =>
    c.tags().flatMap(({ at }) => at!.map(([a, b]) => c.drafts.at(-1)!.slice(a, b)));

  void test(`a space in ${name} after a tag keeps the tag`, async () => {
    const composer = await mount("", false, undefined, undefined, { models: [] });
    await React.act(async () => composer.editor.focus());
    await composer.keys("ask @GPT-6");
    await composer.models(TAG_MODELS);
    assert.deepEqual(tagPieces(), ["GPT-6"], "the start");
    await toggle(composer);
    await composer.keys(" ");
    assert.deepEqual([tagPieces(), placesOf(composer)], [["GPT-6"], ["@GPT-6"]], "after the space");
    await composer.keys("now");
    assert.deepEqual([tagPieces(), placesOf(composer)], [["GPT-6"], ["@GPT-6"]], "after the word");
    const sign = { bold: "**", italic: "*", strike: "~~" }[name];
    assert.equal(composer.drafts.at(-1), `ask @GPT-6 ${sign}now${sign}`);
    await composer.unmount();
  });

  void test(`a space in ${name} between two equal tags keeps both`, async () => {
    const composer = await mount("", false, undefined, undefined, { models: [] });
    const view = composer.editor.pmView;
    await React.act(async () => composer.editor.focus());
    await composer.keys("@GPT-6 @GPT-6 x");
    await composer.models(TAG_MODELS);
    assert.deepEqual(tagPieces(), ["GPT-6", "GPT-6"], "the start");
    await React.act(async () =>
      view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, 7, 8))),
    );
    await toggle(composer);
    assert.equal(view.state.doc.nodeAt(7)!.marks.length, 1, "the space has the formatting");
    assert.deepEqual(tagPieces(), ["GPT-6", "GPT-6"], "shown");
    assert.deepEqual(placesOf(composer), ["@GPT-6", "@GPT-6"], "sent");
    assert.equal(composer.drafts.at(-1), "@GPT-6 @GPT-6 x");
    await composer.unmount();
  });
}

// Each part of a document that can hold a mark character `m` of the serializer: what the user pastes,
// and the node or the mark that must then hold it.
const PARTS: Record<string, { text?: (m: string) => string; html?: (m: string) => string; holds: string }> = {
  text: { text: (m) => ` a${m}b `, holds: "text" },
  "only the character": { text: (m) => m, holds: "text" },
  "a file mention": { text: (m) => ` @src/a${m}b.ts `, holds: "text" },
  "a table": { text: (m) => `c\n\n| a${m} | b |\n| --- | --- |\n| 1 | ${m} |\n\n`, holds: "text" },
  "a heading": { text: (m) => `c\n\n# a${m}b\n\nc`, holds: "heading" },
  "a list": { text: (m) => `c\n\n- a${m}b\n- c\n\nd`, holds: "list_item" },
  "a quote": { text: (m) => `c\n\n> a${m}b\n\nc`, holds: "blockquote" },
  "bold text": { text: (m) => ` **a${m}b** `, holds: "strong" },
  "inline code": { text: (m) => ` \`a${m}b\` `, holds: "code" },
  "inline code with only the character": { text: (m) => ` a \`${m}\` b `, holds: "code" },
  "a code block": { text: (m) => `c\n\n\`\`\`js\na${m}b\n\`\`\`c\n\nc`, holds: "code_block" },
  "the language of a code block": {
    text: (m) => `c\n\n\`\`\`j${m}s\na\n\`\`\`c\n\nc`,
    holds: "code_block",
  },
  "the text of a link": { text: (m) => ` [a${m}b](https://a.com) `, holds: "link" },
  "the title of a link": { text: (m) => ` [a](https://a.com "t${m}") `, holds: "link" },
  "the address of a link": { html: (m) => `<p>a <a href="https://a.com/${m}">b</a> c</p>`, holds: "link" },
  "an address as its own text": {
    html: (m) => `<p>a <a href="https://a.com/${m}">https://a.com/${m}</a> c</p>`,
    holds: "link",
  },
  "the label of an image": { text: (m) => ` ![a${m}b](https://a.com/i.png) `, holds: "image" },
  "the title of an image": { text: (m) => ` ![a](https://a.com/i.png "t${m}") `, holds: "image" },
  "the address of an image": { html: (m) => `<p>a <img src="https://a.com/${m}"> c</p>`, holds: "image" },
};
for (const [name, { text, html, holds }] of Object.entries(PARTS))
  for (const [mark, m] of Object.entries({ "U+FDD0": "\ufdd0", "U+FDD1": "\ufdd1", both: "\ufdd1\ufdd0" }))
    for (const side of ["before", "after"])
      void test(`a mark character keeps the tag ${side} it: ${name}, ${mark}`, async () => {
        const composer = await mount("", false, undefined, undefined, { models: [] });
        const view = composer.editor.pmView;
        await React.act(async () => composer.editor.focus());
        await lateList(composer);
        if (side === "after") await caretAt(composer, 1);
        const before = composer.drafts.length;
        if (text) await paste(composer, text(m));
        else
          await React.act(async () => {
            view.pasteHTML(html!(m), new dom.window.Event("paste") as unknown as ClipboardEvent);
          });
        const held: string[] = [];
        view.state.doc.descendants((node) => {
          if (JSON.stringify(node).includes(m))
            held.push(node.type.name, ...node.marks.map((each) => each.type.name));
        });
        assert.ok(held.includes(holds), `the document holds it in ${holds}, not in ${held.join()}`);
        assert.deepEqual(tagPieces(), ["GPT-6"], "shown");
        assert.ok(composer.drafts.length > before, "the paste gives a draft");
        const draft = composer.drafts.at(-1)!;
        assert.doesNotMatch(draft, /[\ufdd0\ufdd1]/);
        assert.deepEqual(
          composer.tags().map(({ value, at }) => [value, at!.map(([a, b]) => draft.slice(a, b))]),
          [["codex-cli/gpt", ["@GPT-6"]]],
          "sent",
        );
        await composer.unmount();
      });

const card = (name: string) => attachedFile(name, "a,b");
const CARDS: Record<string, { text: string; change: (draft: string) => string; kept: boolean }> = {
  "a dataset card joins": { text: NAMED, change: (d) => putDatasetChip(d, card("r.csv"), null), kept: true },
  "a dataset card joins after a space": {
    text: ` \n${NAMED} `,
    change: (d) => putDatasetChip(d, card("r.csv"), null),
    kept: true,
  },
  "a card joins a draft with a card in the middle": {
    text: ` ${NAMED}\n\n${joinPastes({ text: "", files: [card("r.csv")], pastes: [] })}\n\nplease`,
    change: (d) => `${joinPastes({ text: "", files: [card("s.csv")], pastes: [] })}\n\n${d}`,
    kept: true,
  },
  "the last card leaves": {
    text: ` ${joinPastes({ text: NAMED, files: [card("r.csv")], pastes: [] })}`,
    change: (d) => splitPastes(d).text,
    kept: true,
  },
  "a program changes the words": { text: ` ${NAMED}`, change: (d) => `${d} please`, kept: false },
};
for (const [name, { text, change, kept }] of Object.entries(CARDS))
  void test(`a draft's tags and its cards: ${name}`, async () => {
    const live = {} as ReturnType<typeof useDraftTags> & {
      draft: string;
      setDraft: (text: string) => void;
    };
    function Probe() {
      const [draft, setDraft] = React.useState("");
      const tags = useDraftTags(draft);
      React.useLayoutEffect(() => void Object.assign(live, { draft, setDraft, ...tags }));
      return null;
    }
    const container = document.createElement("div");
    const root = createRoot(container);
    await React.act(async () => root.render(<Probe />));
    await React.act(async () => {
      live.setDraft(text);
      live.setModelTags(text, recordsOf(text, TAG_MODELS));
    });
    assert.equal(live.modelTags.length, 1);
    await React.act(async () => live.setDraft(change(live.draft)));
    const shown = live.modelTags.flatMap(({ at }) => at ?? []);
    assert.deepEqual(shown.map(([start, end]) => live.draft.slice(start, end)), kept ? ["@GPT-6"] : []);
    await React.act(async () => root.unmount());
  });

void test("undo after a send brings the tag back on its own host and effort", async () => {
  const composer = await mount("", false, undefined, undefined, { models: EFFORT_MODELS });
  await React.act(async () => composer.editor.focus());
  await composer.keys("ask @Opus 5.5\u00a0High now");
  const sent = composer.tags();
  assert.deepEqual(sent.map(({ value, effort }) => [value, effort]), [["claude-code/opus", "high"]]);
  // A send right after the last key is one undo step with the typing; this one comes later.
  await React.act(async () => {
    const view = composer.editor.pmView;
    view.dispatch(closeHistory(view.state.tr));
  });
  await composer.set("");
  await composer.models([
    { ...EFFORT_MODELS[0]!, value: "copilot/opus", source: "Copilot", label: "Opus 5.5 · Copilot" },
  ]);
  await React.act(async () => {
    undo(composer.editor.pmView.state, composer.editor.pmView.dispatch);
  });
  assert.deepEqual(composer.tags(), sent);
  assert.deepEqual(tagPieces(), ["Opus 5.5", "\u00a0High"]);
  await composer.unmount();
});

void test("a name pasted while its CLI is signed out stays plain text after the sign-in", async () => {
  const composer = await mount("", false, undefined, undefined, { models: [] });
  await React.act(async () => composer.editor.focus());
  await paste(composer, NAMED);
  await composer.models(TAG_MODELS);
  await composer.keys(" and more");
  assert.deepEqual(tagPieces(), []);
  assert.deepEqual(composer.tags(), []);
  await composer.unmount();
});

void test("a tag's hover card names the source and the effort", async () => {
  const composer = await mount("", false, undefined, undefined, { models: EFFORT_MODELS });
  await composer.keys("ask @Opus 5.5\u00a0High");
  const piece = composer.editor.querySelector("[data-skill-at='model-0']")!;
  await React.act(async () => {
    piece.dispatchEvent(new dom.window.MouseEvent("pointerover", { bubbles: true }));
    await new Promise((resolve) => setTimeout(resolve, 800));
  });
  assert.match(document.body.textContent ?? "", /Opus 5\.5 · Claude Code · Effort: High/i);
  await composer.unmount();
});

void test("Escape keeps the @ menu closed while the same @query grows", async () => {
  const composer = await mount("", false, undefined, undefined, { models: TAG_MODELS });
  await React.act(async () => composer.editor.focus());
  await composer.type("ask @o");
  assert.ok(listbox());
  await composer.press("Escape");
  assert.equal(listbox(), null);
  await composer.type("ask @op");
  assert.equal(listbox(), null, "the same @query stays closed");
  await composer.type("ask @op and @gp");
  assert.ok(listbox(), "a new @ opens the menu again");
  await composer.unmount();
});

void test("a typed @name is a tag, as a typed $skill is; inline code is not", async () => {
  const composer = await mount("", false, undefined, undefined, { models: TAG_MODELS });
  await React.act(async () => composer.editor.focus());
  await composer.keys("ask @GPT-6 now, not `@GPT-6` or @GPT-6x");
  assert.deepEqual(tagPieces(), ["GPT-6"]);
  await composer.press("Enter");
  assert.deepEqual(composer.sent, ["submit"]);
  await composer.unmount();
});

void test("Enter sends by default; with Cmd+Enter chosen, Enter adds a line and Cmd+Enter sends", async () => {
  const usual = await mount("hi", false);
  await usual.press("Enter");
  await usual.unmount();
  assert.deepEqual(usual.sent, ["submit"]);

  setDevicePrefs({ sendKey: "mod-enter" });
  try {
    for (const [streaming, sends] of [
      [false, "submit"],
      [true, "queue:hi"],
    ] as const) {
      const composer = await mount("hi", streaming);
      await composer.press("Enter");
      assert.deepEqual(composer.sent, []);
      assert.equal(composer.editor.querySelectorAll("p").length, 2, "Enter adds a line");
      await composer.type("hi");
      await composer.press("Enter", { metaKey: true });
      await composer.unmount();
      assert.deepEqual(composer.sent, [sends]);
    }
  } finally {
    setDevicePrefs(DEFAULT_DEVICE_PREFS);
  }
});

void test("with steer chosen, Enter and the Send button steer a running reply", async () => {
  const labels = () =>
    [...document.querySelectorAll("button[type=submit]")].map((b) => b.getAttribute("aria-label"));
  // Without onStop the panel's own steer runs, which this mount records.
  const press = async (init?: KeyboardEventInit) => {
    const composer = await mount("hi", true, undefined, undefined, { onStop: undefined });
    const seen = labels();
    await composer.press("Enter", init);
    await composer.unmount();
    return [...composer.sent, ...seen];
  };
  assert.deepEqual(await press(), ["queue:hi", "Add to queue"]);
  setDevicePrefs({ followUp: "steer" });
  try {
    assert.deepEqual(await press(), ["steer:hi", "Steer"]);
    assert.deepEqual(await press({ metaKey: true }), ["queue:hi", "Steer"]);
    const composer = await mount("hi", true, undefined, undefined, { onStop: undefined });
    await React.act(async () => {
      document.querySelector<HTMLButtonElement>("button[type=submit]")!.click();
    });
    await composer.unmount();
    assert.deepEqual(composer.sent, ["steer:hi"]);
  } finally {
    setDevicePrefs(DEFAULT_DEVICE_PREFS);
  }
});

for (const [turn, canSteer, draft, expected] of [
  ["a turn that takes it", true, "hi", ["steer:hi"]],
  ["a turn that takes none", false, "hi", ["next:hi", "stop"]],
  ["any turn, as a command of the CLI,", false, "/deploy now", ["queue:/deploy now"]],
] as const)
  void test(`with steer chosen, a message for ${turn} goes as ${expected.join(" and ")}`, async () => {
    const calls: string[] = [];
    const note = (name: string) => (message: Message) => void calls.push(`${name}:${show(message)}`);
    const before = liveCommands;
    liveCommands = [{ name: "deploy", description: "", cli: "CLI", send: true }];
    setDevicePrefs({ followUp: "steer" });
    try {
      const store = new SteerQueue();
      const composer = await mount(draft, true, undefined, undefined, {
        onStop: () => calls.push("stop"),
        midTurn: {
          ...midTurnOf(() => store, store.getSnapshot()),
          canSteer,
          steer: note("steer"),
          queue: note("queue"),
          interruptWith: note("next"),
        },
      });
      await composer.press("Enter");
      await composer.unmount();
      assert.deepEqual(calls, expected);
    } finally {
      setDevicePrefs(DEFAULT_DEVICE_PREFS);
      liveCommands = before;
    }
  });

for (const [text, mode, joins] of [
  ["go on", "default", true],
  ["plan it", "plan", false],
  ["/deploy now", "default", false],
] as const)
  void test(`the tray's button ${joins ? "adds" : "stops the turn for"} "${text}"`, async () => {
    const calls: string[] = [];
    const before = liveCommands;
    liveCommands = [{ name: "deploy", description: "", cli: "CLI", send: true }];
    const store = new SteerQueue();
    store.setSend(() => true, () => mode);
    store.setBusy(true);
    store.enqueue(text);
    try {
      const composer = await mount("", true, undefined, undefined, {
        onStop: () => calls.push("stop"),
        midTurn: {
          ...midTurnOf(() => store, store.getSnapshot()),
          canSteer: true,
          promote: () => calls.push("promote"),
          interrupt: () => calls.push("interrupt"),
        },
      });
      await React.act(async () =>
        composer.editor
          .closest("form")!
          .querySelector<HTMLButtonElement>(`li [aria-label="${msg("agent.pending.steer")}"]`)!
          .click(),
      );
      await composer.unmount();
      assert.deepEqual(calls, joins ? ["promote"] : ["interrupt", "stop"]);
    } finally {
      liveCommands = before;
    }
  });

void test("with suggestions off, no suggestion shows and none is asked for", async () => {
  const messages = [
    { role: "user" as const, content: "hi" },
    { role: "assistant" as const, content: "hello" },
  ];
  let asked = 0;
  const { useNextPrompt } = await import("./use-next-prompt");
  // A turn that ran here: the hook asks for a suggestion once it ends.
  const runTurn = async (chatId: string) => {
    function Host({ streaming }: { streaming: boolean }) {
      useNextPrompt({
        messages,
        chatId,
        draft: "",
        streaming,
        disabled: false,
        fetcher: (body) => {
          asked += 1;
          assert.equal(body.conversation_id, chatId, "a CLI uses the account of this chat");
          return new Promise<string>(() => {});
        },
      });
      return null;
    }
    const root = createRoot(document.createElement("div"));
    const show = (streaming: boolean) =>
      React.act(async () =>
        root.render(
          <LocaleProvider initialLocale="en">
            <Host streaming={streaming} />
          </LocaleProvider>,
        ),
      );
    await show(true);
    await show(false);
    await React.act(() => new Promise<void>((r) => setTimeout(r, 1500)));
    await React.act(async () => root.unmount());
  };
  try {
    saveSuggestion(localStorage, "chat-on", {
      signature: suggestSignature(messages),
      text: "Run the tests",
      dismissed: false,
    });
    const fetcher = () => new Promise<string>(() => {});
    const composer = await mount("", false, { messages, chatId: "chat-on", fetcher });
    assert.ok(composer.editor.hasAttribute("aria-describedby"));
    await React.act(async () => setDevicePrefs({ suggestions: false }));
    assert.equal(composer.editor.hasAttribute("aria-describedby"), false, "it goes at once");
    await composer.unmount();
    await runTurn("chat-new");
    assert.equal(asked, 0);
    setDevicePrefs({ suggestions: true });
    await runTurn("chat-new");
    assert.equal(asked, 1, "the same turn asks when the setting is on");
  } finally {
    setDevicePrefs(DEFAULT_DEVICE_PREFS);
    localStorage.clear();
  }
});

void test("a suggestion uses the model of its turn, not a later pick", async () => {
  const messages = [
    { role: "user" as const, content: "hi" },
    { role: "assistant" as const, content: "hello" },
  ];
  const asked: Array<string | null> = [];
  const { useNextPrompt } = await import("./use-next-prompt");
  function Host({ streaming, model }: { streaming: boolean; model: string }) {
    useNextPrompt({
      messages,
      model,
      chatId: "chat-pick",
      draft: "",
      streaming,
      disabled: false,
      fetcher: (body) => {
        asked.push(body.model);
        return Promise.resolve("");
      },
    });
    return null;
  }
  const root = createRoot(document.createElement("div"));
  const show = (streaming: boolean, model: string) =>
    React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <Host streaming={streaming} model={model} />
        </LocaleProvider>,
      ),
    );
  const wait = () => React.act(() => new Promise<void>((r) => setTimeout(r, 1000)));
  try {
    await show(false, "old");
    await show(true, "first");
    await show(true, "second");
    await show(false, "second");
    await wait();
    await show(false, "third");
    await wait();
    assert.deepEqual(asked, ["first"]);
  } finally {
    await React.act(async () => root.unmount());
    localStorage.clear();
  }
});

void test("a new focusKey gives the composer focus, and its menu opens above it", async () => {
  const composer = await mount("/", false, undefined, undefined, { focusKey: 1 });
  await React.act(() => new Promise<void>((resolve) => setTimeout(resolve, 30)));
  assert.ok(document.activeElement === composer.editor);
  const form = composer.editor.closest("form")!;
  assert.ok(form.querySelector(".bui-menu")!.classList.contains("bottom-full"));
  await composer.unmount();
});

void test("a chat that the @ menu picks goes to the agent with its id, and its title names nothing", async () => {
  const chats = [{ id: "c-1", title: "Login fix with @src/app.py" }];
  const composer = await mount("", false, undefined, ["src/app.py"], { chats });
  await React.act(async () => composer.editor.focus());
  await composer.type("see @login");
  await composer.press("Enter");
  await composer.keys("now");
  assert.equal(composer.value(), "see [Login fix with @src/app.py](/chat?chat=c-1) now");
  assert.match(composer.shown(), /⟦.*Login fix with @src\/app\.py.*⟧ now$/, "only the title is a model's text");
  assert.deepEqual(composer.sent, []);
  await composer.unmount();
});

const KEY = `ghp_${"aBC1".repeat(9)}`;
/** Pastes text as the browser does; a jsdom page has no clipboard event of its own. */
async function pasteText(composer: Mounted, text: string) {
  const paste = new dom.window.Event("paste", { bubbles: true, cancelable: true });
  Object.defineProperty(paste, "clipboardData", { value: { getData: () => text, files: [] } });
  // ProseMirror makes an empty one when the rest of a paste goes in.
  Object.assign(globalThis, { ClipboardEvent: dom.window.Event });
  await React.act(async () => void composer.editor.dispatchEvent(paste));
  return paste;
}
const chips = () => document.body.textContent!.includes("Secure the key");
async function withLocalMode(run: () => Promise<void>) {
  dom.window.__APP_ENV__ = { apiUrl: "https://api.test", appVersion: "test", localMode: true };
  try {
    await run();
  } finally {
    dom.window.__APP_ENV__ = undefined;
  }
}

void test("a pasted key becomes a chip, and no message goes out before the user decides", () =>
  withLocalMode(async () => {
    for (const streaming of [false, true]) {
      const composer = await mount("Deploy with ", streaming);
      const paste = await pasteText(composer, `GITHUB_TOKEN=${KEY}\nthen restart`);
      assert.equal(paste.defaultPrevented, true);
      assert.equal(chips(), true);
      assert.match(composer.value(), /then restart/);
      await composer.press("Enter");
      await composer.press("Enter", { metaKey: true });
      assert.deepEqual(composer.sent, []);
      assert.ok(composer.drafts.every((draft) => !draft.includes(KEY)));
      await composer.unmount();
    }
  }));

void test("a paste without a key is unchanged, and a plain paste looks for no key", () =>
  withLocalMode(async () => {
    const composer = await mount("", false);
    await pasteText(composer, "just some words");
    assert.equal(composer.value(), "just some words");
    assert.equal(chips(), false);
    await composer.unmount();

    const plain = await mount("", false);
    await plain.press("v", { code: "KeyV", metaKey: true, shiftKey: true });
    await pasteText(plain, KEY);
    assert.equal(chips(), false);
    assert.equal(plain.editor.pmView.state.doc.textContent, KEY);
    await plain.unmount();
  }));

void test("the hosted app looks for no key in a paste", async () => {
  const composer = await mount("", false);
  await pasteText(composer, KEY);
  assert.equal(chips(), false);
  await composer.unmount();
});

void test("Cmd+Enter starts a new chat in the background, and steers in a running chat", async () => {
  const started: string[] = [];
  const extra = { onSubmitInBackground: () => void started.push("background") };
  const fresh = await mount("go", false, undefined, undefined, extra);
  await fresh.press("Enter", { metaKey: true });
  assert.deepEqual([started, fresh.sent], [["background"], []]);
  await fresh.press("Enter");
  assert.deepEqual([started, fresh.sent], [["background"], ["submit"]]);
  await fresh.unmount();

  const running = await mount("go", true, undefined, undefined, extra);
  await running.press("Enter", { metaKey: true });
  assert.deepEqual([started.length, running.sent], [1, ["steer:go"]]);
  await running.unmount();

  // A chat that has messages gets no such function, so the key sends as before.
  const old = await mount("go", false);
  await old.press("Enter", { metaKey: true });
  assert.deepEqual(old.sent, ["submit"]);
  await old.unmount();

  setDevicePrefs({ sendKey: "mod-enter" });
  try {
    const mod = await mount("go", false, undefined, undefined, extra);
    await mod.press("Enter", { metaKey: true });
    assert.deepEqual([started.length, mod.sent], [1, ["submit"]]);
    await mod.press("Enter", { metaKey: true, shiftKey: true });
    assert.deepEqual([started.length, mod.sent], [2, ["submit"]]);
    await mod.unmount();
  } finally {
    setDevicePrefs({ sendKey: DEFAULT_DEVICE_PREFS.sendKey });
  }
});

const when = (...names: string[]) =>
  names
    .map((name) =>
      name.startsWith("!")
        ? ({ type: "not", node: { type: "identifier", name: name.slice(1) } } as const)
        : ({ type: "identifier", name } as const),
    )
    .reduce((left, right) => ({ type: "and", left, right }) as never);
/** The engine's defaults for the keys that send, in its order. */
const SEND_RULES = [
  { command: "thread.steerQueuedMessage", key: "mod+shift+enter", condition: when("!terminalFocus") }, // gitleaks:allow
  { command: "thread.editQueuedMessage", key: "alt+arrowup", condition: when("composerFocus") },
  { command: "composer.sendAlternate", key: "mod+enter", condition: when("composerFocus", "turnRunning") },
  { command: "composer.sendBackground", key: "mod+enter", condition: when("composerFocus", "draftThreadRoute") },
  { command: "composer.sendAndNewThread", key: "mod+alt+enter", condition: when("composerFocus", "!draftThreadRoute") },
];
const withRules = async (rules: Parameters<typeof setKeyRules>[0], run: () => Promise<void>) => {
  setKeyRules(rules);
  try {
    await run();
  } finally {
    setKeyRules(null);
    setDevicePrefs(DEFAULT_DEVICE_PREFS);
  }
};
const ctrl = { ctrlKey: true };

void test("the engine's own rules send as the fixed keys do", () =>
  withRules(SEND_RULES, async () => {
    const went: unknown[] = [];
    const go = (to: string, sent: boolean) => void went.push([to, sent]);
    const running = await mount("go", true, undefined, undefined, { onSubmitAndGo: go });
    await running.press("Enter", ctrl);
    assert.deepEqual(running.sent, ["steer:go"]);
    await running.unmount();
    const idle = await mount("go", false, undefined, undefined, { onSubmitAndGo: go });
    await idle.press("Enter", ctrl);
    assert.deepEqual(idle.sent, ["submit"], "an idle chat sends");
    await idle.press("Enter", { ...ctrl, altKey: true });
    assert.deepEqual([...went], [["new", false]]);
    await idle.unmount();
    const fresh = await mount("go", false, undefined, undefined, {
      onSubmitInBackground: () => void went.push("background"),
    });
    await fresh.press("Enter", ctrl);
    assert.equal(went.at(-1), "background");
    assert.deepEqual(fresh.sent, []);
    // With Cmd/Ctrl+Enter as the send key, the saved rule moves to Shift.
    setDevicePrefs({ sendKey: "mod-enter" });
    await fresh.press("Enter", ctrl);
    assert.equal(went.length, 2);
    assert.deepEqual(fresh.sent, ["submit"]);
    await fresh.press("Enter", { ...ctrl, shiftKey: true });
    assert.equal(went.length, 3);
    await fresh.unmount();
  }));

void test("new keys for the sending commands work, and the old ones only send", () =>
  withRules(
    [
      { command: "composer.sendAlternate", key: "mod+alt+j" },
      { command: "composer.sendAndNewThread", key: "mod+alt+k" },
      { command: "composer.sendAndNextThread", key: "mod+alt+l" },
    ],
    async () => {
      const went: unknown[] = [];
      const extra = { onSubmitAndGo: (to: string, sent: boolean) => void went.push([to, sent]) };
      const press = async (streaming: boolean, key: string, init: KeyboardEventInit) => {
        const composer = await mount("go", streaming, undefined, undefined, extra);
        await composer.press(key, init);
        await composer.unmount();
        return composer.sent;
      };
      const alt = { ctrlKey: true, altKey: true };
      assert.deepEqual(await press(true, "j", { ...alt, code: "KeyJ" }), ["steer:go"]);
      assert.deepEqual(await press(true, "Enter", ctrl), ["queue:go"], "the old key does as Enter");
      await press(false, "k", { ...alt, code: "KeyK" });
      await press(false, "l", { ...alt, code: "KeyL" });
      assert.deepEqual(went, [
        ["new", false],
        ["next", false],
      ]);
      assert.deepEqual(await press(false, "Enter", alt), []);
      assert.equal(went.length, 2, "the old keys no longer open a chat");
    },
  ));

void test("Enter keys that belong to another command do not send", () =>
  withRules([{ command: "chat.new", key: "mod+enter" }], async () => {
    for (const streaming of [false, true]) {
      const composer = await mount("go", streaming);
      await composer.press("Enter", ctrl);
      assert.deepEqual(composer.sent, []);
      await composer.unmount();
    }
  }));

void test("the user's keys send the first queued message and edit the last one", () =>
  withRules(
    [
      { command: "thread.steerQueuedMessage", key: "mod+alt+j" },
      { command: "thread.editQueuedMessage", key: "mod+alt+u" },
    ],
    async () => {
      const store = new SteerQueue();
      store.enqueue(asMessage({ text: "one", modelParts: [] }));
      store.enqueue(asMessage({ text: "two", modelParts: [] }));
      const promoted: string[] = [];
      const midTurn = {
        ...midTurnOf(() => store, store.getSnapshot()),
        canSteer: true,
        promote: (id: string) => void promoted.push(id),
      };
      const first = midTurn.queued[0]!.id;
      const composer = await mount("draft", true, undefined, undefined, { midTurn });
      await composer.press("Enter", { ...ctrl, shiftKey: true });
      assert.deepEqual(promoted, [], "the old key is free");
      await composer.press("j", { ...ctrl, altKey: true, code: "KeyJ" });
      assert.deepEqual(promoted, [first]);
      // The key works outside the text box too.
      await React.act(async () => {
        document.body.dispatchEvent(
          new dom.window.KeyboardEvent("keydown", { key: "j", code: "KeyJ", ctrlKey: true, altKey: true, bubbles: true, cancelable: true }),
        );
      });
      assert.deepEqual(promoted, [first, first]);
      await composer.press("u", { ...ctrl, altKey: true, code: "KeyU" });
      assert.match(composer.value(), /two/);
      assert.match(composer.value(), /draft/, "the draft stays");
      await composer.unmount();
    },
  ));

void test("Esc stops the reply only while it is the user's key for it", () =>
  withRules([{ command: "thread.stop", key: "mod+alt+." }], async () => {
    let stops = 0;
    const composer = await mount("", true, undefined, undefined, { onStop: () => void stops++ });
    await composer.press("Escape");
    assert.equal(stops, 0);
    await composer.press(".", { ...ctrl, altKey: true, code: "Period" });
    assert.equal(stops, 1);
    await composer.unmount();
  }));

void test("files go with a message during a reply when the turn takes them", async () => {
  const extra = { media: [{ id: "shot", name: "shot.png", kind: "image" as const, url: "blob:shot" }] };
  let ready = false;
  const composer = await mount("look", true, undefined, undefined, {
    mediaWaiting: true,
    composeMidTurn: () => (ready ? { message: asMessage({ text: "look", modelParts: [] }), extra } : null),
  });
  await composer.press("Enter", { metaKey: true });
  assert.deepEqual({ sent: composer.sent, drafts: composer.drafts }, { sent: [], drafts: [] }, "an upload still runs");
  ready = true;
  await composer.press("Enter", { metaKey: true });
  assert.deepEqual({ sent: composer.sent, drafts: composer.drafts }, { sent: ["steer:look"], drafts: [""] });
  await composer.unmount();
});

void test("Cmd+Alt+Enter sends and opens a new chat, and Shift opens the next one", async () => {
  for (const streaming of [false, true]) {
    const gone: unknown[] = [];
    const extra = { onSubmitAndGo: (to: string, sent: boolean) => void gone.push([to, sent]) };
    const composer = await mount("go", streaming, undefined, undefined, extra);
    await composer.press("Enter", { metaKey: true, altKey: true });
    assert.deepEqual(gone, [["new", streaming]]);
    assert.equal(composer.sent.length, streaming ? 1 : 0, "the running reply gets the message first");
    await composer.unmount();
    const next = await mount("go", streaming, undefined, undefined, extra);
    await next.press("Enter", { ctrlKey: true, altKey: true, shiftKey: true });
    assert.deepEqual(gone[1], ["next", streaming]);
    await next.unmount();
    const empty = await mount("", streaming, undefined, undefined, extra);
    await empty.press("Enter", { metaKey: true, altKey: true });
    assert.equal(gone.length, 2, "nothing to send keeps the chat");
    await empty.unmount();
  }
});

type KeyRules = NonNullable<Parameters<typeof setKeyRules>[0]>;
const is = (name: string) => ({ type: "identifier" as const, name });
const not = (name: string) => ({ type: "not" as const, node: is(name) });
const and = (...[first, ...rest]: Array<NonNullable<KeyRules[number]["condition"]>>) =>
  rest.reduce((left, right) => ({ type: "and" as const, left, right }), first!);
/** The engine's own keys for the send commands. */
const SEND_KEYS: KeyRules = [
  { command: "thread.steerQueuedMessage", key: "mod+shift+enter", condition: not("terminalFocus") }, // gitleaks:allow
  { command: "composer.sendAlternate", key: "mod+enter", condition: and(is("composerFocus"), is("turnRunning")) },
  { command: "composer.sendBackground", key: "mod+enter", condition: and(is("composerFocus"), is("draftThreadRoute")) },
  { command: "composer.sendAndNewThread", key: "mod+alt+enter", condition: and(is("composerFocus"), not("draftThreadRoute")) },
  {
    command: "composer.sendAndNextThread",
    key: "mod+enter",
    condition: and(is("composerFocus"), not("draftThreadRoute"), not("turnRunning")),
  },
];
/** The same commands with keys that the user chose. */
const OWN_KEYS: KeyRules = SEND_KEYS.map((rule, at) => ({ ...rule, key: `alt+${"qwert"[at]}` }));
const MOD = { ctrlKey: true };
const ALT = { altKey: true };

void test("the user's key for Stop stops the reply, and Esc does not any more", async () => {
  setKeyRules([{ command: "thread.stop", key: "alt+q" }]);
  try {
    let stops = 0;
    const composer = await mount("draft", true, undefined, undefined, { onStop: () => void stops++ });
    await composer.press("Escape");
    assert.equal(stops, 0);
    await composer.press("q", ALT);
    assert.equal(stops, 1);
    await composer.unmount();
  } finally {
    setKeyRules(null);
  }
});

void test("the send commands follow the engine's keys and the user's own", async () => {
  const done: string[] = [];
  const background = { onSubmitInBackground: () => void done.push("background") };
  const go = { onSubmitAndGo: (to: string) => void done.push(to) };
  const cases = [
    { extra: background, streaming: false, keys: MOD, own: "e", gives: "background" },
    { extra: go, streaming: false, keys: { ...MOD, ...ALT }, own: "r", gives: "new" },
    { extra: go, streaming: false, keys: MOD, own: "t", gives: "next" },
    { extra: go, streaming: true, keys: MOD, own: "w", gives: "steer:go" },
  ] as const;
  try {
    for (const { extra, streaming, keys, own, gives } of cases) {
      for (const rules of [SEND_KEYS, OWN_KEYS]) {
        setKeyRules(rules);
        done.length = 0;
        const composer = await mount("go", streaming, undefined, undefined, extra);
        if (rules === SEND_KEYS) await composer.press("Enter", keys);
        else await composer.press(own, ALT);
        assert.deepEqual([...done, ...composer.sent], [gives]);
        await composer.unmount();
      }
    }
    // Enter alone still sends, and a key that lost its command does only that.
    const plain = await mount("go", false, undefined, undefined, go);
    done.length = 0;
    await plain.press("Enter");
    await plain.press("Enter", { ...MOD, ...ALT });
    assert.deepEqual([...done, ...plain.sent], ["submit"]);
    await plain.unmount();
  } finally {
    setKeyRules(null);
  }
});

void test("with Cmd+Enter as the send key, the send commands on that key take Shift too", async () => {
  setDevicePrefs({ sendKey: "mod-enter" });
  // Without the queue command, which has the same keys then.
  setKeyRules(SEND_KEYS.slice(1));
  try {
    const gone: string[] = [];
    const composer = await mount("go", false, undefined, undefined, { onSubmitAndGo: (to: string) => void gone.push(to) });
    await composer.press("Enter", MOD);
    assert.deepEqual([gone, composer.sent], [[], ["submit"]]);
    await composer.press("Enter", { ...MOD, shiftKey: true });
    assert.deepEqual([gone, composer.sent], [["next"], ["submit"]]);
    await composer.unmount();
  } finally {
    setKeyRules(null);
    setDevicePrefs({ sendKey: DEFAULT_DEVICE_PREFS.sendKey });
  }
});

void test("the user's key sends the first queued message, in the message box and outside it", async () => {
  setKeyRules(OWN_KEYS);
  try {
    const promoted: string[] = [];
    const store = new SteerQueue();
    const midTurn = {
      ...midTurnOf(() => store, store.getSnapshot()),
      canSteer: true,
      queued: [{ id: "one", text: "first" }],
      promote: (id: string) => void promoted.push(id),
    } as unknown as NonNullable<ComposerProps["midTurn"]>;
    const composer = await mount("draft", true, undefined, undefined, { midTurn });
    await composer.press("Enter", { ...MOD, shiftKey: true });
    assert.deepEqual(promoted, [], "the old key does nothing");
    await composer.press("q", ALT);
    assert.deepEqual(promoted, ["one"]);
    await React.act(async () => {
      document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "q", altKey: true, bubbles: true, cancelable: true }));
    });
    assert.deepEqual(promoted, ["one", "one"]);
    await composer.unmount();
  } finally {
    setKeyRules(null);
  }
});

const slashSkills = [
  { name: "review", description: "Read a change" },
  { name: "deploy", description: "Ship it" },
];
const slashNames = () =>
  [...(listbox()?.querySelectorAll('[role="option"] bdi[dir="ltr"]') ?? [])].map((name) => name.textContent);
const cliReview: SlashCommand = { name: "review", description: "The CLI's own", cli: "Claude Code", send: true };

void test('the "/" menu lists the skills after the commands, and a pick puts "$name" in the draft', async () => {
  const composer = await mount("", false, undefined, undefined, { skills: slashSkills });
  await React.act(async () => composer.editor.focus());
  await composer.type("/");
  assert.deepEqual(slashNames().slice(-2), ["/skill:review", "/skill:deploy"]);
  await composer.type("/dep");
  assert.deepEqual(slashNames(), ["/skill:deploy"]);
  await composer.press("Enter");
  assert.equal(composer.drafts.at(-1), "$deploy ");
  assert.deepEqual([composer.ran, composer.sent], [[], []]);
});

void test("a skill that the CLI lists as its own command has one row", async () => {
  liveCommands = [...commands, cliReview];
  try {
    const composer = await mount("", false, undefined, undefined, { skills: slashSkills });
    await React.act(async () => composer.editor.focus());
    await composer.type("/");
    assert.deepEqual(slashNames().slice(-2), ["/review", "/skill:deploy"]);
  } finally {
    liveCommands = commands;
  }
});

void test('the setting hides the skills from "/" and keeps them in "@"', async () => {
  liveCommands = [...commands, cliReview];
  setDevicePrefs({ skillsInSlashMenu: false } as never);
  try {
    const composer = await mount("", false, undefined, undefined, { skills: slashSkills });
    await React.act(async () => composer.editor.focus());
    await composer.type("/");
    assert.ok(slashNames().includes("/new"));
    assert.ok(!slashNames().some((name) => /review|deploy/.test(name!)), slashNames().join());
    await composer.type("@dep");
    assert.match(listbox()!.textContent!, /deploy/);
  } finally {
    setDevicePrefs(DEFAULT_DEVICE_PREFS);
    liveCommands = commands;
  }
});

void test("the setting for plain text shows the Markdown of the draft with no format", async () => {
  const bold = () => document.querySelector(".ProseMirror strong");
  await mount("a **word**", false);
  assert.equal(bold()?.textContent, "word");
  await React.act(async () => setDevicePrefs({ formattedDraft: false } as never));
  try {
    assert.equal(bold(), null);
    assert.ok(document.querySelector(".ProseMirror")!.textContent!.includes("a **word**"));
  } finally {
    await React.act(async () => setDevicePrefs(DEFAULT_DEVICE_PREFS));
  }
  assert.equal(bold()?.textContent, "word");
});

void test("the dictation shortcut taps or holds, as Settings says", async () => {
  const stopped: string[] = [];
  let give: Array<() => void> = [];
  const devices = {
    getUserMedia: () =>
      new Promise((done) =>
        give.push(() => done({ getTracks: () => [{ stop: () => void stopped.push("mic") }] })),
      ),
    enumerateDevices: async () => [],
  };
  Object.defineProperty(dom.window.navigator, "mediaDevices", { configurable: true, value: devices });
  Object.assign(globalThis, { MediaRecorder: class {} });
  const settle = () => React.act(() => new Promise<void>((done) => setTimeout(done, 10)));
  const mic = () =>
    [...document.querySelectorAll<HTMLButtonElement>("button")].find(
      (el) => el.getAttribute("aria-label") === msg("agent.composer.record"),
    )!;
  try {
    for (const [mode, dropped] of [["hold", true], ["toggle", false]] as const) {
      give = [];
      stopped.length = 0;
      setDevicePrefs({ dictationKeyMode: mode });
      const composer = await mount("", false, undefined, undefined, { dictation: true });
      const keys = { key: "d", code: "KeyD", shiftKey: true, metaKey: true };
      await composer.press("d", keys);
      await settle();
      assert.equal(give.length, 1, "the press opens the microphone");
      assert.equal(mic().disabled, true);
      await React.act(async () => {
        window.dispatchEvent(new dom.window.KeyboardEvent("keyup", { ...keys, bubbles: true }));
      });
      // A released hold has no owner for the microphone, so it closes as soon as it opens.
      if (dropped) {
        give[0]!();
        await settle();
        assert.deepEqual(stopped, ["mic"]);
      } else assert.equal(stopped.length, 0);
      await composer.unmount();
    }
  } finally {
    setDevicePrefs({ dictationKeyMode: DEFAULT_DEVICE_PREFS.dictationKeyMode });
    Reflect.deleteProperty(dom.window.navigator, "mediaDevices");
    Reflect.deleteProperty(globalThis, "MediaRecorder");
  }
});

async function pasteNothing(composer: Mounted, take: () => Promise<Uint8Array | null>, data: object = {}) {
  const desktop = dom.window as unknown as { skynetDesktop?: unknown };
  desktop.skynetDesktop = { takeWslImagePaste: take };
  const paste = new dom.window.Event("paste", { bubbles: true, cancelable: true });
  Object.defineProperty(paste, "clipboardData", {
    value: { getData: () => "", files: [], types: ["text/plain"], ...data },
  });
  await React.act(async () => {
    composer.editor.dispatchEvent(paste);
  });
  delete desktop.skynetDesktop;
  return paste;
}

void test("a picture from the clipboard of Windows goes into the draft, and a Send waits for it", async () => {
  const media: File[] = [];
  const composer = await mount("look", false, undefined, undefined, {
    onMediaFiles: (files) => void media.push(...files),
    onSubmit: () => void composer.sent.push(`submit:${media.length}`),
  });
  let finish = (_png: Uint8Array | null) => {};
  const paste = await pasteNothing(composer, () => new Promise((resolve) => (finish = resolve)));
  assert.equal(paste.defaultPrevented, true);
  await composer.press("Enter");
  assert.deepEqual(composer.sent, []);
  await React.act(async () => finish(new Uint8Array([137, 80, 78, 71])));
  assert.deepEqual(media.map(({ name, type, size }) => [name, type, size]), [["image.png", "image/png", 4]]);
  assert.deepEqual(composer.sent, ["submit:1"]);
  await composer.unmount();
});

void test("a second paste does not free the Send while the first picture is open", async () => {
  const media: File[] = [];
  const composer = await mount("look", false, undefined, undefined, {
    onMediaFiles: (files) => void media.push(...files),
    onSubmit: () => void composer.sent.push(`submit:${media.length}`),
  });
  let finish = (_png: Uint8Array | null) => {};
  await pasteNothing(composer, () => new Promise((resolve) => (finish = resolve)));
  await composer.press("Enter");
  // The app answers at once that it reads already.
  await pasteNothing(composer, async () => null);
  assert.deepEqual(composer.sent, []);
  await React.act(async () => finish(new Uint8Array([137, 80, 78, 71])));
  assert.deepEqual(composer.sent, ["submit:1"]);
  await composer.unmount();
});

void test("a paste with text, a file or another type does not read the clipboard of Windows", async () => {
  const composer = await mount("", false, undefined, undefined, { onMediaFiles: () => {} });
  let reads = 0;
  const take = async () => (reads++, null);
  await pasteNothing(composer, take, { getData: () => "words" });
  await pasteNothing(composer, take, { files: [new NodeFile(["a"], "a.txt")], types: ["Files"] });
  await pasteNothing(composer, take, { types: ["text/html"] });
  assert.equal(reads, 0);
  await pasteNothing(composer, take);
  assert.equal(reads, 1);
  await composer.press("Enter");
  assert.deepEqual(composer.sent, ["submit"], "an empty clipboard leaves the Send free");
  await composer.unmount();
});

for (const [keys, action] of [
  [{}, "queue"],
  [{ metaKey: true }, "steer"],
] as const)
  void test(`during a reply, ${action} waits for a picture that the app still reads`, async () => {
    const media: File[] = [];
    const sent: string[] = [];
    const store = new SteerQueue({ steer: () => {}, send: () => {} } as never);
    const composer = await mount("look", true, undefined, undefined, {
      onMediaFiles: (files) => void media.push(...files),
      midTurn: {
        ...midTurnOf(() => store, store.getSnapshot()),
        canSteer: true,
        steer: () => void sent.push(`steer:${media.length}`),
        queue: () => void sent.push(`queue:${media.length}`),
      },
    });
    let finish = (_png: Uint8Array | null) => {};
    await pasteNothing(composer, () => new Promise((resolve) => (finish = resolve)));
    await composer.press("Enter", keys);
    assert.deepEqual(sent, []);
    await React.act(async () => finish(new Uint8Array([137, 80, 78, 71])));
    assert.deepEqual(sent, [`${action}:1`]);
    await composer.unmount();
  });
