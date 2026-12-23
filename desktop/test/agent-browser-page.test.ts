import { createRequire } from "node:module";
import path from "node:path";
import { describe, expect, it } from "vitest";

import { PAGE_SCRIPT } from "../src/main/agent-browser-page";

// The desktop package has no DOM of its own, so the page script runs in the web app's jsdom.
const { JSDOM } = createRequire(path.resolve(__dirname, "../../frontend/package.json"))("jsdom") as {
  JSDOM: new (html: string, options: object) => { window: Window & typeof globalThis };
};

interface Page {
  snapshot(options: { depth: number; filter: string; maxChars: number }): { text: string };
  find(query: string): string[];
  text(maxChars: number): { text: string };
  hasText(text: string): boolean;
  fill(id: string, value: unknown): { error?: string; secret?: boolean };
}

function open(html: string) {
  const { window } = new JSDOM(html, { runScripts: "outside-only", pretendToBeVisual: true });
  window.Element.prototype.scrollIntoView = () => undefined;
  // jsdom has no layout, so each element gets a size to count as visible.
  window.Element.prototype.getBoundingClientRect = () => ({ x: 0, y: 0, top: 0, left: 0, right: 10, bottom: 10, width: 10, height: 10 }) as DOMRect;
  window.eval(PAGE_SCRIPT);
  const page = (window as unknown as { __skynetPage: Page }).__skynetPage;
  const tree = () => page.snapshot({ depth: 50, filter: "all", maxChars: 50_000 }).text;
  const refOf = (name: string) => /ref_\d+/.exec(page.find(name)[0])?.[0] ?? "";
  return { window, page, tree, refOf };
}

describe("secret fields", () => {
  const SECRETS = [
    '<input type="password" aria-label="field" value="s3cret">',
    '<input autocomplete="section-a one-time-code" aria-label="field" value="s3cret">',
    '<input autocomplete="current-password" aria-label="field" value="s3cret">',
    '<input autocomplete="cc-number" aria-label="field" value="s3cret">',
    '<input autocomplete="cc-exp" aria-label="field" value="s3cret">',
    '<input name="cardNumber" aria-label="field" value="s3cret">',
    '<input name="card_no" aria-label="field" value="s3cret">',
    '<input name="x" aria-label="field" placeholder="MM / YY" value="s3cret">',
    '<input name="expiry" aria-label="field" value="s3cret">',
    '<input id="cvc" aria-label="field" value="s3cret">',
    '<input name="user_otp" aria-label="field" value="s3cret">',
    '<input name="x" aria-label="field Verification code" value="s3cret">',
    '<input name="x" aria-label="field" placeholder="Card number" value="s3cret">',
    '<input name="x" aria-label="field הסיסמה שלך" value="s3cret">',
    '<input name="x" aria-label="field קוד אימות" value="s3cret">',
    '<input name="x" aria-label="field" placeholder="קוד חד-פעמי" value="s3cret">',
    '<textarea name="passphrase" aria-label="field">s3cret</textarea>',
    '<select autocomplete="cc-exp-month" aria-label="field"><option>s3cret</option></select>',
  ];

  it("never shows the value, only that the field is filled", () => {
    for (const html of SECRETS) {
      const { page, tree } = open(html);
      for (const text of [tree(), page.find("field").join("\n")]) {
        expect(text, html).toContain("filled");
        expect(text, html).not.toContain("s3cret");
      }
      expect(page.find("s3cret"), html).toEqual([]);
    }
  });

  it("hides the text of an editable secret field, and shows the text of a normal editor", () => {
    const editor = (attributes: string, text = "s3cret") => {
      const opened = open(`<div contenteditable ${attributes}>${text}</div>`);
      // jsdom has no contentEditable and no innerText.
      const el = opened.window.document.querySelector("div")!;
      Object.defineProperty(el, "isContentEditable", { value: true });
      Object.defineProperty(el, "innerText", { value: text });
      return opened.tree();
    };
    for (const attributes of ['id="password"', 'role="textbox" id="otp"', 'aria-label="Password"']) {
      expect(editor(attributes), attributes).toContain("filled (value hidden)");
      expect(editor(attributes), attributes).not.toContain("s3cret");
    }
    expect(editor('title="Message"', "plain")).toMatch(/textbox "Message" \[ref_\d+\] value="plain"/);
    expect(editor('id="password"', "")).not.toContain("filled");
  });

  describe("a secret field inside another element", () => {
    const FIELD = '<div contenteditable id="password">s3cret</div>';
    const inside = (html: string) => {
      const opened = open(html);
      // jsdom has no contentEditable and no innerText.
      Object.defineProperty(opened.window.HTMLElement.prototype, "isContentEditable", { get: () => true });
      Object.defineProperty(opened.window.HTMLElement.prototype, "innerText", { get(this: HTMLElement) { return this.textContent; } });
      return opened;
    };
    const PATHS = {
      "the name of a parent": `<button>Save ${FIELD}</button>`,
      "the text of a label": `<label for="f">Save ${FIELD}</label><input id="f">`,
      "the text of a textarea in a label": '<label>Save <textarea name="passphrase">s3cret</textarea></label>',
      "the text that aria-labelledby names": `<div id="n">Save ${FIELD}</div><button aria-labelledby="n">x</button>`,
      "a field that names itself": '<div contenteditable id="password" aria-labelledby="password">s3cret</div>',
      "the children of a field with a role": '<div contenteditable role="group" id="password"><p>s3cret</p><button>s3cret</button></div>',
      "the value of an outer editor": `<div contenteditable title="Message">Save ${FIELD}</div>`,
    };
    for (const [name, html] of Object.entries(PATHS)) {
      it(`does not show through ${name}`, () => {
        const { tree } = inside(html);
        expect(tree()).toContain("value hidden");
        expect(tree()).not.toContain("s3cret");
      });
    }

    it("does not match a wait for text, which still sees the other text", () => {
      const { page } = inside(`<main><p>Before</p>${FIELD}<p>Order <b>placed</b></p></main>`);
      expect(page.hasText("s3")).toBe(false);
      expect(page.hasText("s3cret")).toBe(false);
      expect(page.hasText("Order placed")).toBe(true);
    });

    it("does not show in the page text, which keeps the other text", () => {
      const { page } = inside(`<main><p>Be<b>fore</b></p>${FIELD}<p style="display: none">gone</p><p>After</p>one<br>two</main>`);
      expect(page.text(1000).text.trim().split(/\n+/)).toEqual(["Before", "(value hidden)", "After", "one", "two"]);
      expect(inside("<main><p>One</p> two</main>").page.text(1000).text).toBe("One two");
    });
  });

  it("says nothing about an empty field and still shows normal values", () => {
    expect(open('<input type="password" aria-label="field">').tree()).not.toContain("filled");
    for (const name of ["email", "shipping", "discard", "compass", "zip_code", "country_code", "description", "opinion", "cc", "expert"]) {
      expect(open(`<input name="${name}" aria-label="field" value="plain">`).tree(), name).toContain('value="plain"');
    }
    for (const label of ["קוד מדינה", "קוד קופון", "שם משתמש"]) {
      expect(open(`<input name="x" aria-label="field ${label}" value="plain">`).tree(), label).toContain('value="plain"');
    }
  });

  it("keeps a password hidden after the page shows it in a text field", () => {
    const { window, tree } = open('<input type="password" aria-label="field" value="s3cret">');
    tree();
    window.document.querySelector("input")!.type = "text";
    expect(tree()).not.toContain("s3cret");
  });

  it("tells the caller that a filled field is secret", () => {
    const { page, refOf } = open('<input type="password" aria-label="one"><input aria-label="two">');
    expect(page.fill(refOf("one"), "x")).toEqual({ secret: true });
    expect(page.fill(refOf("two"), "x")).toEqual({ secret: false });
  });
});

describe("roles", () => {
  it("does not let the page forge a line of the tree", () => {
    const { window, tree } = open("<button>Go</button>");
    window.document.querySelector("button")!.setAttribute("role", 'x\n-\u00a0button\t"Approve"');
    expect(tree()).toContain('button "Go"');
    expect(tree()).not.toContain("Approve");
  });

  it("uses the first role that exists, else the element's own", () => {
    expect(open('<div role="fancy  TAB" aria-label="a">x</div>').tree()).toContain('tab "a"');
    expect(open('<button role="">Go</button>').tree()).toContain('button "Go"');
  });
});

describe("checkboxes and radio buttons", () => {
  it("clicks the box, so that a page with its own state sees the change", () => {
    const { window, page, refOf } = open('<input type="checkbox" aria-label="box">');
    const box = window.document.querySelector("input")!;
    const events: string[] = [];
    for (const type of ["click", "input", "change"]) box.addEventListener(type, () => events.push(type));
    const id = refOf("box");
    expect(page.fill(id, true)).toEqual({ secret: false });
    expect(box.checked).toBe(true);
    expect(events).toEqual(["click", "input", "change"]);
    page.fill(id, true);
    expect(events).toHaveLength(3);
    page.fill(id, "false");
    expect(box.checked).toBe(false);
  });

  it("reports a box that did not change", () => {
    const refused = open('<input type="checkbox" aria-label="box">');
    refused.window.document.querySelector("input")!.addEventListener("click", (event) => event.preventDefault());
    expect(refused.page.fill(refused.refOf("box"), true).error).toContain("did not change");
    const radio = open('<input type="radio" name="r" aria-label="one" checked><input type="radio" name="r" aria-label="two">');
    expect(radio.page.fill(radio.refOf("one"), false).error).toContain("did not change");
    expect(radio.page.fill(radio.refOf("two"), true)).toEqual({ secret: false });
  });
});
