import { describe, expect, it, vi } from "vitest";
import { PhoneApproval } from "../src/main/phone-approval";
import type { StartResult } from "../src/main/hosted-link";

const page = (state: string) => `https://app.example.test/desktop/link?state=${state}`;

function setup() {
  const backend = { state: { enabled: true, connection: "unapproved" } as { enabled: boolean; connection: string } | null };
  let pages = 0;
  const start = vi.fn(async (): Promise<StartResult> => ({ ok: true, url: page(`s${++pages}`) }));
  const finish = vi.fn(async (): Promise<{ ok: true } | { ok: false; reason: "failed"; detail: string }> => ({ ok: true }));
  const openBrowser = vi.fn(async (_url: string) => {});
  const onApproved = vi.fn();
  const approval = new PhoneApproval({ link: () => ({ start, finish }), read: async () => backend.state, openBrowser, onApproved, log: () => {} });
  return { approval, backend, start, finish, openBrowser, onApproved };
}

describe("PhoneApproval", () => {
  it("opens one page that asks for phone control, and takes its answer one time", async () => {
    const { approval, start, finish, openBrowser, onApproved } = setup();
    // Two presses at once are one page.
    expect(await Promise.all([approval.ask(), approval.ask()])).toEqual([true, true]);
    expect(start.mock.calls).toEqual([[undefined, true]]);
    expect(openBrowser.mock.calls).toEqual([[page("s1")]]);
    const answer = { kind: "code", code: "c", state: "s1" } as const;
    expect(await approval.take(answer)).toBe(true);
    expect(finish.mock.calls).toEqual([["c", "s1"]]);
    expect(onApproved).toHaveBeenCalledOnce();
    expect(await approval.take(answer)).toBe(false);
    expect(finish).toHaveBeenCalledOnce();
  });

  it.each([
    ["phone control is off", { enabled: false, connection: "off" }],
    ["the approval is there", { enabled: true, connection: "online" }],
    ["the server did not answer yet", { enabled: true, connection: "connecting" }],
    ["the backend does not run", null],
  ])("opens no page while %s", async (_name, state) => {
    const { approval, backend, start } = setup();
    backend.state = state;
    expect(await approval.ask()).toBe(true);
    expect(start).not.toHaveBeenCalled();
  });

  it("ignores every link that is not the answer of the open page", async () => {
    const { approval, finish } = setup();
    expect(await approval.take({ kind: "code", code: "c", state: "s1" })).toBe(false);
    await approval.ask();
    await approval.ask();
    // The second page replaced the first one.
    for (const link of [{ kind: "open" }, { kind: "code", code: "c", state: "s1" }, { kind: "denied", state: null }, { kind: "error", error: "x", state: "other" }] as const) {
      expect(await approval.take(link)).toBe(false);
    }
    expect(finish).not.toHaveBeenCalled();
    expect(await approval.take({ kind: "code", code: "c", state: "s2" })).toBe(true);
  });

  it.each([
    ["the person says no", { kind: "denied", state: "s1" }],
    ["the page fails", { kind: "error", error: "x", state: "s1" }],
    ["the server refuses the code", { kind: "code", code: "c", state: "s1" }],
  ] as const)("opens no new page by itself after %s, and the button opens one", async (_name, link) => {
    const { approval, finish, openBrowser, onApproved } = setup();
    finish.mockResolvedValue({ ok: false, reason: "failed", detail: "x" });
    await approval.ask();
    expect(await approval.take(link)).toBe(true);
    expect(onApproved).not.toHaveBeenCalled();
    expect(openBrowser).toHaveBeenCalledOnce();
    expect(await approval.ask()).toBe(true);
    expect(openBrowser).toHaveBeenCalledTimes(2);
  });

  it("takes no approval after the person turned phone control off", async () => {
    const { approval, backend, finish } = setup();
    await approval.ask();
    backend.state = { enabled: false, connection: "off" };
    expect(await approval.take({ kind: "code", code: "c", state: "s1" })).toBe(true);
    expect(finish).not.toHaveBeenCalled();
  });

  it("says when no page opened, and then takes no answer", async () => {
    const { approval, start, openBrowser } = setup();
    start.mockResolvedValueOnce({ ok: false, reason: "failed", detail: "HTTP 500" });
    expect(await approval.ask()).toBe(false);
    openBrowser.mockRejectedValueOnce(new Error("no browser"));
    expect(await approval.ask()).toBe(false);
    expect(await approval.take({ kind: "code", code: "c", state: "s1" })).toBe(false);
  });
});
