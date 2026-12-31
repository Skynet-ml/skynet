import { expect, it, vi } from "vitest";

import { PageLeave } from "../src/main/page-leave";

function page(answer = false) {
  const raw = vi.fn(async () => ({}) as unknown);
  const askUser = vi.fn(() => answer);
  const leave = new PageLeave(raw, askUser);
  const seen: [string, unknown][] = [];
  leave.listen((method, params) => seen.push([method, params]));
  /** The page blocks an unload, as Electron reports it. True when the page may go. */
  const block = () => {
    const event = { defaultPrevented: false, preventDefault: vi.fn() };
    leave.message("Page.javascriptDialogOpening", { type: "beforeunload" });
    leave.preventUnload(event);
    const left = event.preventDefault.mock.calls.length > 0;
    leave.message("Page.javascriptDialogClosed", { result: left });
    return left;
  };
  return { raw, askUser, leave, seen, block };
}

it("keeps the agent's blocked navigation until the agent answers, and sends it again after a yes", async () => {
  const { raw, leave, seen, block, askUser } = page();
  await leave.send("Page.navigate", { url: "https://b.test/" });
  expect(block()).toBe(false);
  // The agent still sees an open question: the early close stays here.
  expect(seen).toEqual([["Page.javascriptDialogOpening", { type: "beforeunload" }]]);
  await leave.send("Page.handleJavaScriptDialog", { accept: true });
  expect(raw).not.toHaveBeenCalledWith("Page.handleJavaScriptDialog", expect.anything());
  expect(raw).toHaveBeenLastCalledWith("Page.navigate", { url: "https://b.test/" });
  expect(block()).toBe(true);
  expect(seen).toHaveLength(2);
  expect(seen[1]).toEqual(["Page.javascriptDialogClosed", { result: true, userInput: "" }]);
  expect(askUser).not.toHaveBeenCalled();
});

it("stays on the page after a no", async () => {
  const { raw, leave, seen, block } = page();
  await leave.send("Page.reload");
  block();
  await leave.send("Page.handleJavaScriptDialog", { accept: false });
  expect(raw).toHaveBeenCalledOnce();
  expect(seen.at(-1)).toEqual(["Page.javascriptDialogClosed", { result: false, userInput: "" }]);
});

it("gives the agent's answer to the page for an ordinary dialog", async () => {
  const { raw, leave, seen } = page();
  leave.message("Page.javascriptDialogOpening", { type: "confirm", message: "Sure?" });
  await leave.send("Page.handleJavaScriptDialog", { accept: true });
  expect(raw).toHaveBeenCalledWith("Page.handleJavaScriptDialog", { accept: true });
  leave.message("Page.javascriptDialogClosed", { result: true });
  expect(seen.map(([method]) => method)).toEqual(["Page.javascriptDialogOpening", "Page.javascriptDialogClosed"]);
});

it("asks the user only for the user's own navigation", () => {
  const yes = page(true);
  yes.leave.userLeaves();
  expect(yes.block()).toBe(true);
  expect(yes.block()).toBe(false);
  expect(yes.askUser).toHaveBeenCalledOnce();
  const started = page(true);
  started.leave.userLeaves();
  started.leave.started({ isMainFrame: true, isSameDocument: false });
  // A script of the page starts this one.
  expect(started.block()).toBe(false);
});

it("closes the agent's question when the page goes away by itself", async () => {
  const { leave, seen, block } = page();
  await leave.send("Page.navigate", { url: "https://b.test/" });
  block();
  leave.started({ isMainFrame: true, isSameDocument: true });
  expect(seen).toHaveLength(1);
  leave.started({ isMainFrame: true, isSameDocument: false });
  expect(seen.at(-1)).toEqual(["Page.javascriptDialogClosed", { result: true, userInput: "" }]);
});
