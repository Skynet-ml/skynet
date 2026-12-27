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
  const stub = path.join(
    frontend,
    "src/features/optimizations/components/__fixtures__/style-stub.ts",
  );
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
  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    value: dom.window.navigator,
  });
  dom.window.matchMedia = (query: string) =>
    ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} }) as never;
  (dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
    buildActiveCatalog("en");

  const { createRoot } = await import("react-dom/client");
  // DOMPurify binds to the window it finds at import, so the picker loads after jsdom.
  const { AskQuestions, QuestionChoices } = await import("./question-choices");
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
      const [answers, setAnswers] = React.useState<Answers>(
        questions.map(() => ({ picks: [], other: "" })),
      );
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
          el.dispatchEvent(
            new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }),
          );
        }),
      type: (input: HTMLInputElement, value: string) =>
        React.act(async () => {
          const setter = Object.getOwnPropertyDescriptor(
            dom.window.HTMLInputElement.prototype,
            "value",
          )!.set!;
          setter.call(input, value);
          input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
        }),
      unmount: async () => {
        await React.act(async () => root.unmount());
        host.remove();
      },
    };
  }

  test("one single-select question sends at its pick, with no tabs and no submit button", async () => {
    const view = await mount([question("Which?")]);
    assert.equal(view.all("[role=tab]").length, 0);
    assert.equal(view.all("[role=checkbox]").length, 0);
    await view.click(view.byText("button[aria-pressed]", "B"));
    assert.deepEqual(view.sent, [[{ picks: ["B"], other: "" }]]);
    assert.equal(view.all("button").filter((b) => /Submit|Next/.test(b.textContent!)).length, 0);
    await view.unmount();
  });

  test("several questions show tabs; the last open pick sends every answer at once", async () => {
    const view = await mount([question("First?"), question("Second?")], { title: "Setup" });
    const tabs = view.all("[role=tab]");
    assert.deepEqual(
      tabs.map((tab) => tab.textContent),
      ["First?", "Second"],
    );
    assert.equal(tabs[0]!.getAttribute("aria-selected"), "true");
    await view.click(view.byText("button[aria-pressed]", "A"));
    // A pick moves on to the next open question.
    assert.equal(view.all("[role=tab]")[1]!.getAttribute("aria-selected"), "true");
    assert.equal(view.sent.length, 0);
    assert.doesNotMatch(view.host.textContent!, /Review your answers|Submit/);
    await view.click(view.byText("button[aria-pressed]", "B"));
    assert.deepEqual(view.sent, [
      [
        { picks: ["A"], other: "" },
        { picks: ["B"], other: "" },
      ],
    ]);
    await view.unmount();
  });

  test("a pick on an earlier question goes back to the open one, then sends", async () => {
    const view = await mount([question("First?"), question("Second?"), question("Third?")]);
    await view.click(view.all("[role=tab]")[1]!);
    await view.click(view.byText("button[aria-pressed]", "B"));
    // Third is the next open question after Second.
    assert.equal(view.all("[role=tab]")[2]!.getAttribute("aria-selected"), "true");
    await view.click(view.byText("button[aria-pressed]", "A"));
    // First is still open, so the picker wraps around to it.
    assert.equal(view.all("[role=tab]")[0]!.getAttribute("aria-selected"), "true");
    assert.equal(view.sent.length, 0);
    await view.click(view.byText("button[aria-pressed]", "A"));
    assert.equal(view.sent.length, 1);
    await view.unmount();
  });

  test("the picker has no typed Other row: the composer is the free-text path", async () => {
    const view = await mount([question("Which?")]);
    assert.equal(view.all("input").length, 0);
    assert.equal(view.all("[data-ask-option]").length, 2);
    assert.doesNotMatch(view.host.textContent!, /Type something/);
    await view.unmount();
  });

  test("multi-select shows checkboxes with no Next button; Enter moves on, then sends", async () => {
    const view = await mount([question("Which ones?", { multiSelect: true }), question("Then?")]);
    const boxes = view.all("[role=checkbox]");
    assert.equal(boxes.length, 2);
    await view.click(boxes[0]!);
    await view.click(view.all("[role=checkbox]")[1]!);
    assert.deepEqual(
      view.all("[role=checkbox]").map((box) => box.getAttribute("aria-checked")),
      ["true", "true"],
    );
    // Only a touch device shows the control that does what Enter does.
    const touch = view.all("button").filter((b) => /Submit|Next/.test(b.textContent!));
    assert.equal(touch.length, 1);
    assert.match(touch[0]!.className, /(^|\s)hidden(\s|$)/);
    // A check does not move on; Enter does.
    assert.equal(view.all("[role=tab]")[0]!.getAttribute("aria-selected"), "true");
    await view.key(view.all("[role=checkbox]")[0]!, "Enter");
    assert.equal(view.all("[role=tab]")[1]!.getAttribute("aria-selected"), "true");
    await view.click(view.byText("button[aria-pressed]", "A"));
    assert.deepEqual(view.sent, [
      [
        { picks: ["A", "B"], other: "" },
        { picks: ["A"], other: "" },
      ],
    ]);
    await view.unmount();
  });

  test("a lone multi-select question sends on Enter, and Enter with no check does nothing", async () => {
    const view = await mount([question("Which ones?", { multiSelect: true })]);
    await view.key(view.all("[role=checkbox]")[0]!, "Enter");
    assert.equal(view.sent.length, 0);
    await view.click(view.all("[role=checkbox]")[1]!);
    await view.key(view.all("[role=checkbox]")[1]!, "Enter");
    assert.deepEqual(view.sent, [[{ picks: ["B"], other: "" }]]);
    await view.unmount();
  });

  test("a touch device moves a multi-select question on, then sends, with its own control", async () => {
    const view = await mount([
      question("Which ones?", { multiSelect: true }),
      question("And then?", { multiSelect: true }),
    ]);
    const control = (text: string) => view.byText("button", text) as HTMLButtonElement;
    assert.equal(control("Next question").disabled, true);
    await view.click(view.all("[role=checkbox]")[0]!);
    assert.match(
      control("Next question").className,
      /\[@media\(hover:none\)_and_\(pointer:coarse\)\]:inline-flex/,
    );
    await view.click(control("Next question"));
    assert.equal(view.all("[role=tab]")[1]!.getAttribute("aria-selected"), "true");
    await view.click(view.all("[role=checkbox]")[1]!);
    await view.click(control("Submit answers"));
    assert.deepEqual(view.sent, [
      [
        { picks: ["A"], other: "" },
        { picks: ["B"], other: "" },
      ],
    ]);
    await view.unmount();
  });

  test("a click that does not focus its checkbox still lets Enter send", async () => {
    const view = await mount([question("Which ones?", { multiSelect: true })]);
    // jsdom's click(), like Safari's, does not focus the button.
    (document.activeElement as HTMLElement | null)?.blur();
    await view.click(view.all("[role=checkbox]")[0]!);
    const focused = document.activeElement as HTMLElement;
    assert.ok(focused.closest("[data-ask-rows]"), "focus moves into the option rows");
    await view.key(focused, "Enter");
    assert.deepEqual(view.sent, [[{ picks: ["A"], other: "" }]]);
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
    const view = await mount([
      question("Which?", { options: [{ label: "A", preview }, { label: "B" }] }),
    ]);
    await React.act(async () => view.byText("button[aria-pressed]", "A").focus());
    const region = view.host.querySelector("[role=region]");
    assert.ok(region, "the preview shows when its option has focus");
    const html = region.innerHTML;
    assert.match(html, /<b>B<\/b>/);
    assert.doesNotMatch(html, /<script|<img|<style|<a\b|onerror|onclick|href=|src=/i);
    assert.equal(region.querySelector("a, button, input, [tabindex]"), null);
    assert.equal((dom.window as unknown as { hit?: number }).hit, undefined);
    await view.unmount();
  });

  test("the question text shows for a lone question; multi-select hints and shows empty boxes", async () => {
    const lone = await mount([question("Which one?")]);
    assert.match(lone.host.textContent!, /Which one\?/);
    assert.match(lone.host.textContent!, /hint/);
    await lone.unmount();
    const multi = await mount([question("Which ones?", { multiSelect: true })]);
    assert.match(multi.host.textContent!, /Which ones\?/);
    assert.match(multi.host.textContent!, /Select all that apply, then press Enter/);
    assert.doesNotMatch(multi.host.textContent!, /hint/);
    // Every unchecked option still shows an empty checkbox badge.
    for (const box of multi.all("[role=checkbox]"))
      assert.ok(box.querySelector("span[aria-hidden]"));
    await multi.unmount();
  });

  test("Up and Down wrap through the options; Tab and Shift+Tab move between questions", async () => {
    const view = await mount([question("First?", { multiSelect: true }), question("Second?")]);
    const focused = () => document.activeElement as HTMLElement;
    const rows = view.all("[data-ask-option]");
    assert.equal(rows.length, 2);
    assert.deepEqual(
      rows.map((row) => row.tabIndex),
      [0, -1],
    );
    await React.act(async () => rows[0]!.focus());
    await view.key(focused(), "ArrowDown");
    assert.equal(focused(), view.all("[data-ask-option]")[1]);
    await view.key(focused(), "ArrowDown");
    assert.equal(focused(), view.all("[data-ask-option]")[0]);
    await view.key(focused(), "Tab");
    assert.equal(view.all("[role=tab]")[1]!.getAttribute("aria-selected"), "true");
    assert.equal(focused(), view.all("[data-ask-option]")[0]);
    await React.act(async () => {
      focused().dispatchEvent(
        new dom.window.KeyboardEvent("keydown", {
          key: "Tab",
          shiftKey: true,
          bubbles: true,
          cancelable: true,
        }),
      );
    });
    assert.equal(view.all("[role=tab]")[0]!.getAttribute("aria-selected"), "true");
    await view.unmount();
  });

  test("the preview follows focus, hover overrides it until the pointer leaves", async () => {
    const view = await mount([
      question("Which?", {
        options: [
          { label: "A", preview: "<p>Plan A</p>" },
          { label: "B" },
          { label: "C", preview: "<p>Plan C</p>" },
        ],
      }),
    ]);
    const option = (label: string) => view.byText("button[aria-pressed]", label);
    const region = () => view.host.querySelector("[role=region]");
    const pointer = (el: HTMLElement, type: string) =>
      React.act(async () => {
        el.dispatchEvent(
          new dom.window.MouseEvent(type, {
            bubbles: true,
            relatedTarget: type === "pointerout" ? view.host : null,
          }),
        );
      });
    await React.act(async () => option("A").focus());
    assert.match(region()!.textContent!, /Plan A/);
    assert.equal(option("A").getAttribute("aria-describedby"), region()!.id);
    await pointer(option("C"), "pointerover");
    assert.match(region()!.textContent!, /Plan C/);
    assert.equal(option("A").getAttribute("aria-describedby"), null);
    await pointer(option("C"), "pointerout");
    assert.match(region()!.textContent!, /Plan A/);
    await React.act(async () => option("B").focus());
    assert.equal(region(), null, "an option with no preview shows none");
    await view.unmount();
  });

  test("the answered card shows every option, marks the picks, and adds the typed text", async () => {
    const { AnsweredQuestion } = await import("./answered-question");
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    const options = [
      { label: "train.csv", description: "Training rows" },
      { label: "test.csv", description: "" },
      { label: "notes.md", description: "" },
    ];
    await React.act(async () =>
      root.render(
        h(AnsweredQuestion, {
          text: "sent",
          answers: [
            {
              question: "Which files?",
              answer: "train.csv, notes.md, all of them",
              options,
              picks: ["train.csv", "notes.md"],
              other: "all of them",
            },
          ],
        }),
      ),
    );
    const rows = Array.from(host.querySelectorAll("li"));
    assert.deepEqual(
      rows.map((li) => [li.textContent, li.hasAttribute("data-picked")]),
      [
        ["1train.csvTraining rows", true],
        ["2test.csv", false],
        ["3notes.md", true],
        ["all of them", true],
      ],
    );
    assert.equal(rows[3]!.className, rows[0]!.className);
    assert.ok(rows[3]!.querySelector(":scope > svg:last-child"), "the typed text has the check too");
    assert.equal(rows[1]!.getAttribute("aria-hidden"), "true");
    assert.doesNotMatch(host.textContent!, /[{}"]/);
    await React.act(async () => root.unmount());
    host.remove();
  });

  test("a filled row's badge keeps a visible frame, also on hover; other rows stay as they are", async () => {
    const badge = (row: HTMLElement) => row.querySelector<HTMLElement>("[aria-hidden]")!;
    const framed = (row: HTMLElement) => {
      assert.match(row.className, /\bon-ink-fill\b/);
      assert.match(badge(row).className, /(^|\s)border border-primary-foreground\/60 bg-primary-foreground\/15(\s|$)/);
      // The row's own fill, or its hover tint, would hide the frame and the number.
      assert.doesNotMatch(badge(row).className, /on-primary|on-ink-fill|group-hover:/);
    };
    const plain = (row: HTMLElement) => {
      assert.doesNotMatch(row.className, /\bon-ink-fill\b/);
      assert.match(badge(row).className, /\bborder-border\/70 bg-muted text-muted-foreground\b/);
      assert.match(badge(row).className, /group-hover:text-primary/);
    };

    // Two questions, so a pick does not send and the picker stays.
    const single = await mount([question("First?"), question("Second?")]);
    await single.click(single.all("[data-ask-option]")[0]!);
    await single.click(single.all("[role=tab]")[0]!);
    const [picked, other] = single.all("[data-ask-option]");
    framed(picked!);
    assert.equal(badge(picked!).textContent, "1");
    plain(other!);
    // The step tabs stand on no filled row: one ink highlight slides behind the current tab, and
    // they get no row hover.
    assert.match(single.all("[role=tab]")[0]!.className, /\btext-on-ink-fill\b/);
    const highlights = single.all("[role=tablist] [data-sliding-highlight]");
    assert.equal(highlights.length, 1);
    assert.match(highlights[0]!.className, /\bbg-ink-fill\b/);
    assert.doesNotMatch(single.all("[role=tab]")[1]!.className, /group-hover:/);
    await single.unmount();

    const multi = await mount([question("Which ones?", { multiSelect: true })]);
    await multi.click(multi.all("[role=checkbox]")[0]!);
    const [checked, empty] = multi.all("[role=checkbox]");
    framed(checked!);
    assert.ok(badge(checked!).querySelector("svg"), "the check mark shows");
    assert.match(badge(empty!).className, /\bborder border-border bg-background\b/);
    assert.ok(!badge(empty!).querySelector("svg"));
    await multi.unmount();

    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    await React.act(async () =>
      root.render(
        h(QuestionChoices, { options: [{ label: "A" }, { label: "B" }], selected: "B", onSelect: () => {} }),
      ),
    );
    const cards = Array.from(host.querySelectorAll<HTMLElement>("button"));
    plain(cards[0]!);
    framed(cards[1]!);
    await React.act(async () => root.unmount());
    host.remove();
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
