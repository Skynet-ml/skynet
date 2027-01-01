import { describe, expect, it, vi } from "vitest";
import { microphoneAllowed, setupPermissions } from "../src/main/microphone";

type Handler = (contents: unknown, permission: string, callback: (ok: boolean) => void, details: object) => void;

/** Send one permission request through the handler and return the answer. */
function request(status: string, answer: () => Promise<boolean>, permission: string, details: object, camera = { status: () => "granted", ask: vi.fn(async () => true) }, platform: NodeJS.Platform = "darwin") {
  let handler: Handler | undefined;
  const ask = vi.fn(answer);
  const ses = { setPermissionRequestHandler: (h: unknown) => void (handler = h as Handler) };
  setupPermissions(ses as never, platform, { microphone: { status: () => status, ask }, camera }, () => undefined);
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

describe("setupPermissions", () => {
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
    for (const [permission, details] of [["notifications", {}], ["geolocation", {}], ["media", {}]] as const) {
      const camera = { status: () => "denied", ask: vi.fn(async () => false) };
      const { ask, result } = request("denied", async () => false, permission, details, camera);
      expect(await result).toBe(true);
      expect(ask).not.toHaveBeenCalled();
      expect(camera.ask).not.toHaveBeenCalled();
    }
  });

  it.each(["darwin", "win32", "linux"] as const)("lets no page open a program of the computer on %s", async (platform) => {
    const { result } = request("granted", async () => true, "openExternal", { externalURL: "mailto:a@example.test" }, undefined, platform);
    expect(await result).toBe(false);
  });

  it.each(["win32", "linux"] as const)("allows the microphone and the camera on %s without a question to macOS", async (platform) => {
    const camera = { status: vi.fn(() => "denied"), ask: vi.fn(async () => false) };
    const { ask, result } = request("denied", async () => false, "media", { mediaTypes: ["audio", "video"] }, camera, platform);
    expect(await result).toBe(true);
    for (const call of [ask, camera.ask, camera.status]) expect(call).not.toHaveBeenCalled();
    expect(await request("denied", async () => false, "notifications", {}, camera, platform).result).toBe(true);
  });

  it("asks macOS for the camera, and for both devices when a page wants both", async () => {
    const camera = (status: string, answer = true) => ({ status: () => status, ask: vi.fn(async () => answer) });
    const video = { mediaTypes: ["video"] };
    const only = request("denied", async () => false, "media", video, camera("not-determined"));
    expect(await only.result).toBe(true);
    expect(only.ask).not.toHaveBeenCalled();
    expect(await request("granted", async () => true, "media", video, camera("denied")).result).toBe(false);
    const both = { mediaTypes: ["audio", "video"] };
    expect(await request("granted", async () => true, "media", both, camera("granted")).result).toBe(true);
    expect(await request("granted", async () => true, "media", both, camera("not-determined", false)).result).toBe(false);
    expect(await request("denied", async () => true, "media", both, camera("granted")).result).toBe(false);
  });
});
