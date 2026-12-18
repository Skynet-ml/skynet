import { describe, expect, it, vi } from "vitest";

const setFeedURL = vi.fn();
const checkForUpdates = vi.fn();

vi.mock("electron", () => ({
  app: { isPackaged: true, name: "Skynet", getVersion: () => "1.2.3" },
  autoUpdater: { setFeedURL, checkForUpdates, on: vi.fn() },
  dialog: { showMessageBox: vi.fn() },
  Menu: { buildFromTemplate: vi.fn(), setApplicationMenu: vi.fn() },
}));

vi.mock("node:child_process", () => ({
  execFile: (_file: string, _args: string[], done: (err: null, stdout: string, stderr: string) => void) =>
    done(null, "", "TeamIdentifier=ABCDE12345\n"),
}));

const { startUpdater } = await import("../src/main/updater");

describe("startUpdater", () => {
  it("uses Squirrel's default server type, which reads 204 as no update", async () => {
    vi.stubEnv("SKYNET_DESKTOP_NO_UPDATE", "");
    await startUpdater(() => {}, "/nonexistent-resources");
    expect(setFeedURL).toHaveBeenCalledTimes(1);
    const [options] = setFeedURL.mock.calls[0];
    expect(options).toEqual({ url: expect.stringContaining(`/api/desktop/darwin/${process.arch}/squirrel/update?version=1.2.3`) });
    expect(options).not.toHaveProperty("serverType");
    expect(checkForUpdates).toHaveBeenCalledTimes(1);
    vi.unstubAllEnvs();
  });
});
