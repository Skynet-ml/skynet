import { describe, expect, it, vi } from "vitest";
import { microphoneAllowed, setupMicrophone } from "../src/main/microphone";

type Handler = (contents: unknown, permission: string, callback: (ok: boolean) => void, details: object) => void;

/** Send one permission request through the handler and return the answer. */
function request(status: string, answer: () => Promise<boolean>, permission: string, details: object) {
  let handler: Handler | undefined;
  const ask = vi.fn(answer);
  const ses = { setPermissionRequestHandler: (h: unknown) => void (handler = h as Handler) };
  setupMicrophone(ses as never, { status: () => status, ask }, () => undefined);
  const result = new Promise<boolean>((resolve) => handler?.(null, permission, resolve, details));
  return { ask, result };
}

describe("microphoneAllowed", () => {
  it("asks only when macOS has no answer yet", async () => {
    const ask = vi.fn(async () => true);
    expect(await microphoneAllowed({ status: () => "granted", ask })).toBe(true);
    expect(await microphoneAllowed({ status: () => "denied", ask })).toBe(false);
    expect(await microphoneAllowed({ status: () => "restricted", ask })).toBe(false);
    expect(ask).not.toHaveBeenCalled();
    expect(await microphoneAllowed({ status: () => "not-determined", ask })).toBe(true);
    expect(ask).toHaveBeenCalledOnce();
  });
});

describe("setupMicrophone", () => {
  const audio = { mediaTypes: ["audio"] };

  it("gives the page the answer from macOS", async () => {
    expect(await request("not-determined", async () => true, "media", audio).result).toBe(true);
    expect(await request("not-determined", async () => false, "media", audio).result).toBe(false);
    expect(await request("denied", async () => true, "media", audio).result).toBe(false);
  });

  it("refuses when the question fails, so the page never waits", async () => {
    const failed = request("not-determined", () => Promise.reject(new Error("no")), "media", audio);
    expect(await failed.result).toBe(false);
  });

  it("keeps the default for every other permission", async () => {
    for (const [permission, details] of [["notifications", {}], ["media", { mediaTypes: ["video"] }], ["media", {}]] as const) {
      const { ask, result } = request("denied", async () => false, permission, details);
      expect(await result).toBe(true);
      expect(ask).not.toHaveBeenCalled();
    }
  });
});
