import { expect, it, vi } from "vitest";

const run = vi.hoisted(() => vi.fn(async (_script: string, _timeout: number) => '{"root":{"role":"AXWindow","title":" Buy milk ","value":"","description":"","frame":"","children":[]},"truncated":false}'));
vi.mock("../src/main/capture-windows", () => ({ runScript: run }));

import { parseWindowText, readWindowText } from "../src/main/window-text";

it("reads one window of one process, and never a password field", async () => {
  expect(await readWindowText(20, 'A "quoted" title')).toEqual({ text: "Buy milk", truncated: false });
  const [script] = run.mock.calls[0]!;
  expect(script).toContain("AXUIElementCreateApplication(20)");
  expect(script).toContain(String.raw`const title = "A \"quoted\" title"`);
  expect(script).toContain('=== "AXSecureTextField") continue');
  expect(() => new Function(script)).not.toThrow();
});

const element = (role: string, more: Partial<{ title: string; value: string; description: string; frame: string; children: object[] }> = {}) => ({
  role, title: "", value: "", description: "", frame: "", children: [], ...more,
});
const frame = (x: number, y: number, w: number, h: number) => `<AXValue 0x1> {value = x:${x}.000000 y:${y}.000000 w:${w}.000000 h:${h}.000000 type = kAXValueCGRectType}`;
const answer = (root: object | null, truncated = false) => JSON.stringify({ root, truncated });
const place = { bounds: { x: 100, y: 50, width: 400, height: 300 }, imageSize: { width: 800, height: 600 } };

it("gives null without text, and cuts a long text", () => {
  expect(parseWindowText(answer(null))).toBeNull();
  expect(parseWindowText(answer(element("AXWindow", { children: [element("AXButton")] })), place)).toBeNull();
  const long = parseWindowText(answer(element("AXWindow", { title: "a".repeat(40_000) })))!;
  expect(long.text).toHaveLength(32_000);
  expect(long.truncated).toBe(true);
  expect(long).not.toHaveProperty("tree");
});

it("gives the elements with their places in the picture", () => {
  const raw = element("AXWindow", {
    title: "Plan",
    frame: frame(100, 50, 400, 300),
    children: [
      element("AXGroup", { children: [element("AXGroup", { children: [element("AXStaticText", { value: "Buy milk", frame: frame(110, 60, 50, 20) })] })] }),
      element("AXGroup"),
      element("AXButton", { title: "Save", description: "Save", frame: frame(450, 340, 100, 100) }),
      element("AXLink", { title: "Scrolled away", frame: frame(110, 350, 50, 1) }),
      element("AXLink", { title: "Outside", frame: frame(0, 0, 50, 20) }),
      element("AXLink", { title: "No place" }),
    ],
  });
  expect(parseWindowText(answer(raw), place)).toEqual({
    text: "Plan\nBuy milk\nSave\nScrolled away\nOutside\nNo place",
    truncated: false,
    tree: {
      imageSize: { width: 800, height: 600 },
      truncated: false,
      root: {
        role: "window",
        name: "Plan",
        bounds: { x: 0, y: 0, width: 800, height: 600 },
        children: [
          { role: "static_text", value: "Buy milk", bounds: { x: 20, y: 20, width: 100, height: 40 }, children: [] },
          { role: "button", name: "Save", bounds: { x: 700, y: 580, width: 100, height: 20 }, children: [] },
          { role: "link", name: "Scrolled away", children: [] },
          { role: "link", name: "Outside", children: [] },
          { role: "link", name: "No place", children: [] },
        ],
      },
    },
  });
});

it("cuts a large tree to what a message takes, and says so", () => {
  const children = Array.from({ length: 1_000 }, (_, index) => element("AXButton", { title: `Button ${index}` }));
  const { tree } = parseWindowText(answer(element("AXWindow", { title: "Many", children })), place)!;
  expect(tree!.truncated).toBe(true);
  expect(tree!.root.children.length).toBeGreaterThan(100);
  expect(JSON.stringify(tree).length).toBeLessThanOrEqual(32_000);
});

it("reads the elements of a window with the script, and leaves a password field out", async () => {
  await readWindowText(20, "Plan");
  const script = run.mock.calls.at(-1)![0];
  // A small macOS: an element is an object of its attributes.
  const text = (value: string) => ({ js: value, isNil: () => false, isKindOfClass: (kind: string) => kind === "string" });
  const array = (items: object[]) => ({ count: items.length, objectAtIndex: (at: number) => items[at], isNil: () => false, isKindOfClass: (kind: string) => kind === "array" });
  const secret = { AXRole: text("AXTextField"), AXSubrole: text("AXSecureTextField"), AXValue: text("hunter2") };
  const loop: Record<string, object> = { AXRole: text("AXGroup"), AXTitle: text("Loop") };
  loop.AXChildren = array([loop]);
  const plan = { AXRole: text("AXWindow"), AXTitle: text("Plan"), AXFrame: { js: "x:1 y:2 w:3 h:4", isNil: () => false }, AXChildren: array([{ AXRole: text("AXStaticText"), AXValue: text("Milk") }, secret, loop]) };
  const app = { AXWindows: array([{ AXTitle: text("Other") }, plan]) };
  const mac = Object.assign((name: string) => name, {
    NSString: "string",
    NSArray: "array",
    AXUIElementCreateApplication: () => app,
    AXUIElementSetMessagingTimeout: () => 0,
    CFCopyDescription: (value: object) => value,
    AXUIElementCopyAttributeValue: (one: Record<string, object>, name: string, out: object[]) => (one[name] ? ((out[0] = one[name]), 0) : -1),
  });
  const read = JSON.parse(new Function("ObjC", "$", "Ref", `${script}\nreturn run();`)({ import() {}, bindFunction() {} }, mac, () => [])) as { root: { frame: string; children: Array<{ value: string; title: string }> }; truncated: boolean };
  expect(read.root).toMatchObject({ role: "AXWindow", title: "Plan", frame: "x:1 y:2 w:3 h:4" });
  expect(read.root.children.map(({ title, value }) => title || value)).toEqual(["Milk", "Loop"]);
  expect(JSON.stringify(read)).not.toContain("hunter2");
  // The tree with a loop stops at the depth limit.
  expect(read.truncated).toBe(true);
});
