/** The notice for a running chat that waits for the user. */

import assert from "node:assert/strict";
import path from "node:path";
import test, { beforeEach } from "node:test";
import { fileURLToPath } from "node:url";

import { createJiti } from "jiti";
import { JSDOM } from "jsdom";

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const jiti = createJiti(import.meta.url, { alias: { "@/": `${src}/` } });

const dom = new JSDOM("<!doctype html><div id=root></div>", { url: "http://127.0.0.1:4000/" });
const shown: string[] = [];
class FakeNotification {
  static permission = "granted";
  constructor(title: string) {
    shown.push(title);
  }
}
Object.assign(dom.window, { Notification: FakeNotification });
for (const name of ["window", "document", "localStorage", "Event", "Notification"]) {
  Object.defineProperty(globalThis, name, {
    configurable: true,
    value: name === "window" ? dom.window : (dom.window as unknown as Record<string, unknown>)[name],
  });
}
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
let looking = false;
Object.defineProperty(document, "visibilityState", { get: () => (looking ? "visible" : "hidden") });
document.hasFocus = () => looking;

const React = await import("react");
const { createRoot } = await import("react-dom/client");
const { DEFAULT_DEVICE_PREFS, setDevicePrefs } =
  await jiti.import<typeof import("../lib/device-prefs")>("../lib/device-prefs");
const { useRequestNotification } = await jiti.import<typeof import("./use-completion-notification")>(
  "./use-completion-notification",
);

type Requests = Parameters<typeof useRequestNotification>[0];
function Chat({ requests }: { requests: Requests }) {
  useRequestNotification(requests, () => "waits");
  return null;
}
async function chat() {
  const root = createRoot(document.getElementById("root")!);
  const show = (...requests: Requests) => React.act(async () => root.render(React.createElement(Chat, { requests })));
  return { show, close: () => React.act(async () => root.unmount()) };
}

beforeEach(() => {
  shown.length = 0;
  looking = false;
  setDevicePrefs(DEFAULT_DEVICE_PREFS);
});

void test("a user who is away gets one notice for each request", async () => {
  const { show, close } = await chat();
  await show({ id: "a", shown: true });
  await show({ id: "a", shown: true });
  assert.deepEqual(shown, ["waits"]);
  await show({ id: "a", shown: true }, { id: "b", shown: false });
  assert.equal(shown.length, 2);
  await show();
  await show({ id: "a", shown: true });
  assert.equal(shown.length, 2);
  await close();
});

void test("the chat that the user looks at gives none, and another chat follows the setting", async () => {
  looking = true;
  const { show, close } = await chat();
  await show({ id: "a", shown: true }, { id: "b", shown: false });
  assert.deepEqual(shown, [], "by default only a user who is away gets notices");
  setDevicePrefs({ ...DEFAULT_DEVICE_PREFS, notifyChat: "always" });
  await show({ id: "c", shown: true });
  assert.deepEqual(shown, []);
  await show({ id: "c", shown: true }, { id: "d", shown: false });
  assert.deepEqual(shown, ["waits"]);
  await close();
});

void test("the setting that turns notices off holds", async () => {
  setDevicePrefs({ ...DEFAULT_DEVICE_PREFS, notifyChat: "never" });
  const { show, close } = await chat();
  await show({ id: "a", shown: false });
  assert.deepEqual(shown, []);
  await close();
});
