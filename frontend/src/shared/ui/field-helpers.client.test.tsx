/*
 * Mounts the shared field parts: the search bars, the placeholder Tab fill and the path picker.
 * field-helpers.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://localhost/",
  pretendToBeVisual: true,
});
const view = dom.window as unknown as Record<string, unknown>;
class Observer {
  observe() {}
  unobserve() {}
  disconnect() {}
}
view.ResizeObserver = Observer;
view.__APP_MESSAGES__ = buildActiveCatalog("en");
Object.assign(globalThis, {
  React,
  window: view,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
});
for (const name of Object.getOwnPropertyNames(view)) {
  if (name in globalThis) continue;
  Object.defineProperty(globalThis, name, { configurable: true, get: () => view[name] });
}
const setValue = (field: HTMLInputElement, value: string) => {
  Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(
    field,
    value,
  );
  field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
};
// jsdom has no execCommand. This one inserts as a browser does for an empty field.
document.execCommand = (_command, _ui, text) => {
  setValue(document.activeElement as HTMLInputElement, text!);
  return true;
};

const { createRoot } = await import("react-dom/client");
const { toast } = await import("react-toastify");
const { SearchInput } = await import("./search-input");
const { PlaceholderTabFill } = await import("./placeholder-tab-fill");
const { PathPickerButton } = await import("./path-picker-button");
const { useEditorFind } = await import("./code-editor-find");
const { EditorView } = await import("@codemirror/view");
const { openSearchPanel } = await import("@codemirror/search");

let container: HTMLElement;
let root: ReturnType<typeof createRoot>;
beforeEach(() => {
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});
afterEach(async () => {
  await React.act(async () => root.unmount());
  container.remove();
  delete window.skynetDesktop;
});
after(() => dom.window.close());

const draw = (node: React.ReactNode) => React.act(async () => root.render(node));
const input = () => container.querySelector("input")!;

function Search({ clearable = true }: { clearable?: boolean }) {
  const [value, setValueState] = React.useState("abc");
  return (
    <SearchInput
      aria-label="Search"
      value={value}
      onChange={(e) => setValueState(e.target.value)}
      onClear={clearable ? () => setValueState("") : undefined}
    />
  );
}

void test("the clear button empties the search, keeps the focus in it, and goes away", async () => {
  await draw(<Search />);
  const clear = () => container.querySelector<HTMLButtonElement>('button[aria-label="Clear the search"]');
  await React.act(async () => clear()!.focus());
  await React.act(async () => clear()!.click());
  assert.equal(input().value, "");
  assert.equal(document.activeElement === input(), true);
  assert.equal(clear(), null);
});

void test("a search with no onClear has no clear button", async () => {
  await draw(<Search clearable={false} />);
  assert.equal(container.querySelector("button"), null);
});

function EditorFind() {
  const { extension, panel } = useEditorFind();
  const host = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    const editor = new EditorView({ parent: host.current!, extensions: [extension] });
    openSearchPanel(editor);
    return () => editor.destroy();
  }, [extension]);
  return (
    <>
      <div ref={host} />
      {panel}
    </>
  );
}

void test("the find bar of the code editor has a red border for a bad pattern, also on hover", async () => {
  await draw(<EditorFind />);
  const find = () => container.querySelector<HTMLInputElement>("input[main-field]")!;
  const borders = () =>
    [...find().parentElement!.classList].filter((name) => /^(\S+:)?border-/.test(name)).sort();
  // Tailwind puts has-[] after hover, but focus-within before it: only has-[] keeps the focus border on hover.
  assert.deepEqual(borders(), [
    "border-border/70",
    "has-[input:focus]:border-ring",
    "hover:border-border",
  ]);

  const regex = container.querySelector<HTMLButtonElement>('button[aria-label="Use regular expression"]')!;
  await React.act(async () => regex.click());
  await React.act(async () => setValue(find(), "("));
  assert.equal(find().getAttribute("aria-invalid"), "true");
  assert.deepEqual(borders(), ["border-[#B5654A]", "hover:border-[#B5654A]"]);
});

/** Press Tab in the field. True when the key was used to fill it, so the focus stays. */
async function tab(init: KeyboardEventInit = {}): Promise<boolean> {
  const event = new dom.window.KeyboardEvent("keydown", {
    key: "Tab",
    bubbles: true,
    cancelable: true,
    ...init,
  });
  await React.act(async () => void input().dispatchEvent(event));
  return event.defaultPrevented;
}
function Example(props: React.ComponentProps<"input"> & { "data-tab-fill"?: string | boolean }) {
  const [value, setValueState] = React.useState("");
  return (
    <>
      <PlaceholderTabFill />
      <input {...props} value={value} onChange={(e) => setValueState(e.target.value)} />
    </>
  );
}

void test("Tab fills the example once per focus, and the next Tab moves on", async () => {
  // React writes a bare attribute as "true"; that word is not the example.
  await draw(<Example data-tab-fill placeholder="For example: my-server" />);
  await React.act(async () => input().focus());
  assert.equal(await tab({ shiftKey: true }), false, "Shift+Tab never fills");
  assert.equal(await tab(), true);
  assert.equal(input().value, "my-server", "without the words before the example");
  assert.equal(await tab(), false);
  await React.act(async () => setValue(input(), ""));
  assert.equal(await tab(), false, "an emptied field does not trap the focus");
  await React.act(async () => input().blur());
  await React.act(async () => input().focus());
  assert.equal(await tab(), true, "a new focus fills again");
});

void test("Tab uses the given value, and fills no other field", async () => {
  await draw(<Example data-tab-fill="12" placeholder="e.g. 12" />);
  await React.act(async () => input().focus());
  assert.equal(await tab(), true);
  assert.equal(input().value, "12");

  for (const props of [
    { placeholder: "my-server" },
    { "data-tab-fill": "", placeholder: "pk-lf-…" },
    { "data-tab-fill": "", placeholder: "" },
    { "data-tab-fill": "", placeholder: "my-server", readOnly: true },
  ]) {
    await draw(<Example key={JSON.stringify(props)} {...props} />);
    await React.act(async () => input().focus());
    assert.equal(await tab(), false, JSON.stringify(props));
    assert.equal(input().value, "");
  }
});

void test("the path button shows only with the desktop bridge", async () => {
  await draw(<PathPickerButton kind="folder" onPick={() => {}} />);
  assert.equal(container.querySelector("button"), null);
});

void test("the path button gives the picked path, and nothing after a cancel or an error", async () => {
  const kinds: string[] = [];
  const picked: string[] = [];
  let answer: () => Promise<string | null> = async () => "/opt/homebrew/bin/claude";
  window.skynetDesktop = {
    pickPath: (kind, reader) => {
      kinds.push(`${kind} for ${reader}`);
      return answer();
    },
  };
  await draw(<PathPickerButton kind="file" onPick={(path) => picked.push(path)} />);
  const button = container.querySelector<HTMLButtonElement>('button[aria-label="Choose file…"]')!;
  const click = () => React.act(async () => button.click());
  await click();
  answer = async () => null;
  await click();
  answer = async () => Promise.reject(new Error("no window"));
  await click();
  assert.deepEqual(kinds, Array(3).fill("file for engine"));
  assert.deepEqual(picked, ["/opt/homebrew/bin/claude"]);
  await draw(<PathPickerButton kind="file" reader="computer" onPick={() => {}} />);
  await React.act(async () => container.querySelector<HTMLButtonElement>('button[aria-label="Choose file…"]')!.click());
  assert.equal(kinds.at(-1), "file for computer");
});

void test("a folder for the chats comes from the dialog that records it, and no other path does", async () => {
  const asked: string[] = [];
  const picked: string[] = [];
  window.skynetDesktop = {
    pickFolder: async (_start, reader) => (asked.push(`folder for ${reader}`), "/new"),
    pickPath: async (kind) => (asked.push(`path of ${kind}`), "/setting"),
  };
  const press = () =>
    React.act(async () => container.querySelector<HTMLButtonElement>('button[aria-label="Choose folder…"]')!.click());
  await draw(<PathPickerButton key="chats" kind="folder" take={async (path) => path} onPick={(path) => picked.push(path)} />);
  await press();
  await draw(<PathPickerButton key="setting" kind="folder" onPick={(path) => picked.push(path)} />);
  await press();
  assert.deepEqual(asked, ["folder for engine", "path of folder"]);
  assert.deepEqual(picked, ["/new", "/setting"]);
});

void test("the path button says when Linux cannot open the path", async () => {
  const said: string[] = [];
  const showError = toast.error;
  toast.error = ((text: unknown) => (said.push(String(text)), 1)) as typeof toast.error;
  const picked: string[] = [];
  window.skynetDesktop = {
    pickPath: () => Promise.reject(new Error("Error invoking remote method: Ubuntu does not see this path.")),
  };
  try {
    await draw(<PathPickerButton kind="file" onPick={(path) => picked.push(path)} />);
    await React.act(async () => container.querySelector<HTMLButtonElement>('button[aria-label="Choose file…"]')!.click());
    assert.deepEqual(said, ["The chats run in Linux, and Linux cannot open this path. Choose another one."]);
    assert.deepEqual(picked, []);
  } finally {
    toast.error = showError;
  }
});
