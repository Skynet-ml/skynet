/*
 * Mounts AskQuestions in jsdom. `npm run test:unit` loads this file with
 * node --test, which only loads .ts; the parent part runs this same file
 * again in a jiti child (QUESTION_CHOICES_RENDER=1), where the render part
 * runs with the `@/` alias and JSX support.
 */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { after, it, test } from "node:test";
import { fileURLToPath } from "node:url";

const here = fileURLToPath(import.meta.url);

if (process.env.QUESTION_CHOICES_RENDER !== "1") {
  // fileURLToPath decodes %20 and the like, so a path with spaces still resolves.
  const frontend = path.resolve(path.dirname(here), "../../../..");
  // The picker's module imports the skeleton's CSS, which node cannot load.
  const stub = path.join(frontend, "src/features/optimizations/components/__fixtures__/style-stub.ts");
  void it("AskQuestions render tests pass", () => {
    const result = spawnSync(path.join(frontend, "node_modules/.bin/jiti"), [here], {
      cwd: frontend,
      encoding: "utf8",
      // A jsdom child can hang on a failed assert; a timeout makes it fail instead.
      timeout: 120_000,
      env: {
        ...process.env,
        NODE_TEST_CONTEXT: undefined,
        QUESTION_CHOICES_RENDER: "1",
        JITI_JSX: "1",
        JITI_ALIAS: JSON.stringify({
          "@/": `${path.join(frontend, "src")}/`,
          "react-loading-skeleton/dist/skeleton.css": stub,
        }),
      },
    });
    assert.equal(result.status, 0, `${result.stdout}\n${result.stderr}`);
  });
} else {
  await renderTests();
}

/** Run the jsdom checks; only the jiti child calls this. */
async function renderTests() {
  const React = await import("react");
  const { JSDOM } = await import("jsdom");
  const { buildActiveCatalog } = await import("@/shared/lib/messages.server");

  const dom = new JSDOM("<!doctype html><html><body></body></html>", {
    url: "https://example.test/",
    pretendToBeVisual: true,
  });
  // jsdom does not inherit `direction` from a parent, as a browser does; this
  // reads it from the nearest `dir` so the picker sees the page's direction.
  const computedStyle = (el: Element) => {
    const style = dom.window.getComputedStyle(el);
    const dir = el.closest("[dir]")?.getAttribute("dir") ?? "ltr";
    return new Proxy(style, {
      get: (target, key) => (key === "direction" ? dir : Reflect.get(target, key)),
    });
  };
  Object.assign(globalThis, {
    React,
    window: dom.window,
    self: dom.window,
    document: dom.window.document,
    HTMLElement: dom.window.HTMLElement,
    HTMLInputElement: dom.window.HTMLInputElement,
    Element: dom.window.Element,
    Node: dom.window.Node,
    Event: dom.window.Event,
    MouseEvent: dom.window.MouseEvent,
    KeyboardEvent: dom.window.KeyboardEvent,
    MutationObserver: dom.window.MutationObserver,
    DocumentFragment: dom.window.DocumentFragment,
    getComputedStyle: computedStyle,
    requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
    cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
  dom.window.matchMedia = (query: string) =>
    ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} }) as never;
  (dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");

  const { createRoot } = await import("react-dom/client");
  // DOMPurify binds to the window it finds at import, so the picker loads after jsdom.
  const { AskQuestions } = await import("./question-choices");
  type Questions = Parameters<typeof AskQuestions>[0]["questions"];
  type Answers = Parameters<typeof AskQuestions>[0]["answers"];
  const h = React.createElement;

  after(() => dom.window.close());

  const question = (text: string, extra: Partial<Questions[number]> = {}): Questions[number] => ({
    question: text,
    header: text.slice(0, 6),
    multiSelect: false,
    options: [{ label: "A" }, { label: "B", description: "The second" }],
    ...extra,
  });

  /** Mount the picker with the caller's answer state, as GeneralistPanel does. */
  async function mount(questions: Questions, { dir = "ltr", title = "" } = {}) {
    const sent: Answers[] = [];
    let declined = 0;
    const host = document.createElement("div");
    host.dir = dir;
    host.style.direction = dir;
    document.body.append(host);
    function Harness() {
      const [answers, setAnswers] = React.useState<Answers>(questions.map(() => ({ picks: [], other: "" })));
      return h(AskQuestions, {
        title,
        questions,
        answers,
        onAnswersChange: setAnswers,
        onSubmit: (all: Answers) => sent.push(all),
        onDecline: () => (declined += 1),
        hint: "hint",
      });
    }
    const root = createRoot(host);
    await React.act(async () => root.render(h(Harness)));
    const all = (selector: string) => Array.from(host.querySelectorAll<HTMLElement>(selector));
    const byText = (selector: string, text: string) => {
      const el = all(selector).find((node) => node.textContent?.includes(text));
      assert.ok(el, `${selector} with ${text}`);
      return el;
    };
    return {
      host,
      sent,
      declined: () => declined,
      all,
      byText,
      click: (el: HTMLElement) => React.act(async () => el.click()),
      key: (el: HTMLElement, key: string) =>
        React.act(async () => {
          el.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
        }),
      type: (input: HTMLInputElement, value: string) =>
        React.act(async () => {
          const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
          setter.call(input, value);
          input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
        }),
      unmount: async () => {
        await React.act(async () => root.unmount());
        host.remove();
      },
    };
  }

  test("one single-select question sends at its pick, with no tabs or review", async () => {
    const view = await mount([question("Which?")]);
    assert.equal(view.all("[role=tab]").length, 0);
    assert.equal(view.all("[role=checkbox]").length, 0);
    await view.click(view.byText("button[aria-pressed]", "B"));
    assert.deepEqual(view.sent, [[{ picks: ["B"], other: "" }]]);
    await view.unmount();
  });

  test("several questions show tabs, then the review with the warning and Submit", async () => {
    const view = await mount([question("First?"), question("Second?")], { title: "Setup" });
    const tabs = view.all("[role=tab]");
    assert.deepEqual(
      tabs.map((tab) => tab.textContent),
      ["First?", "Second", "Submit"],
    );
    assert.equal(tabs[0]!.getAttribute("aria-selected"), "true");
    await view.click(view.byText("button[aria-pressed]", "A"));
    // A pick moves on to the next question.
    assert.equal(view.all("[role=tab]")[1]!.getAttribute("aria-selected"), "true");
    assert.equal(view.sent.length, 0);
    await view.click(view.all("[role=tab]")[2]!);
    assert.match(view.host.textContent!, /Review your answers/);
    assert.match(view.host.textContent!, /You have not answered all questions/);
    const dd = view.all("dd").map((el) => el.textContent);
    assert.deepEqual(dd, ["A", "Not answered"]);
    await view.click(view.byText("button", "Submit answers"));
    assert.deepEqual(view.sent, [
      [
        { picks: ["A"], other: "" },
        { picks: [], other: "" },
      ],
    ]);
    await view.unmount();
  });

  test("Other is a text input; Enter sends a lone question's typed answer", async () => {
    const view = await mount([question("Which?")]);
    const input = view.all("input")[0] as HTMLInputElement;
    assert.equal(input.placeholder, "Type something.");
    await view.type(input, "My own");
    await view.key(input, "Enter");
    assert.deepEqual(view.sent, [[{ picks: [], other: "My own" }]]);
    await view.unmount();
  });

  test("multi-select shows checkboxes and Next, and keeps every pick", async () => {
    const view = await mount([question("Which ones?", { multiSelect: true }), question("Then?")]);
    const boxes = view.all("[role=checkbox]");
    assert.equal(boxes.length, 2);
    await view.click(boxes[0]!);
    await view.click(view.all("[role=checkbox]")[1]!);
    assert.deepEqual(
      view.all("[role=checkbox]").map((box) => box.getAttribute("aria-checked")),
      ["true", "true"],
    );
    // A check does not move on; Next does.
    assert.equal(view.all("[role=tab]")[0]!.getAttribute("aria-selected"), "true");
    await view.click(view.byText("button", "Next"));
    assert.equal(view.all("[role=tab]")[1]!.getAttribute("aria-selected"), "true");
    await view.unmount();
  });

  test("Escape declines", async () => {
    const view = await mount([question("First?"), question("Second?")]);
    await view.key(view.all("[data-ask-option]")[0]!, "Escape");
    assert.equal(view.declined(), 1);
    assert.equal(view.sent.length, 0);
    await view.unmount();
  });

  test("a preview drops scripts, handlers and remote resources", async () => {
    const preview =
      '<p>Plan <b>B</b></p><script>window.hit = 1</script><img src="https://x.test/a.png" onerror="window.hit = 2">' +
      '<a href="https://x.test" onclick="window.hit = 3">link</a><style>p{}</style>';
    const view = await mount([question("Which?", { options: [{ label: "A", preview }, { label: "B" }] })]);
    await React.act(async () => view.byText("button[aria-pressed]", "A").focus());
    const region = view.host.querySelector("[role=region]");
    assert.ok(region, "the preview shows when its option has focus");
    const html = region.innerHTML;
    assert.match(html, /<b>B<\/b>/);
    assert.doesNotMatch(html, /<script|<img|<style|onerror|onclick|href=|src=/i);
    assert.equal((dom.window as unknown as { hit?: number }).hit, undefined);
    await view.unmount();
  });

  test("Left and Right arrows mirror in RTL", async () => {
    const selected = (view: Awaited<ReturnType<typeof mount>>) =>
      view.all("[role=tab]").findIndex((tab) => tab.getAttribute("aria-selected") === "true");
    const ltr = await mount([question("First?"), question("Second?")]);
    await ltr.key(ltr.all("[data-ask-option]")[0]!, "ArrowRight");
    assert.equal(selected(ltr), 1);
    await ltr.unmount();
    const rtl = await mount([question("First?"), question("Second?")], { dir: "rtl" });
    await rtl.key(rtl.all("[data-ask-option]")[0]!, "ArrowLeft");
    assert.equal(selected(rtl), 1);
    await rtl.key(rtl.all("[data-ask-option]")[0]!, "ArrowRight");
    assert.equal(selected(rtl), 0);
    await rtl.unmount();
  });
}
