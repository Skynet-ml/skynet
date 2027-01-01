import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";

const setFeedURL = vi.fn();
const checkForUpdates = vi.fn();
const quitAndInstall = vi.fn();
const showMessageBox = vi.fn(async (_options: { message: string; buttons: string[] }) => ({ response: 1 }));
const onUpdater = vi.fn<(event: string, handler: (...args: unknown[]) => void) => void>();
const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>();

vi.mock("electron", () => ({
  app: { isPackaged: true, name: "Skynet", getVersion: () => "1.2.3" },
  autoUpdater: { setFeedURL, checkForUpdates, quitAndInstall, on: onUpdater },
  dialog: { showMessageBox },
  Menu: { buildFromTemplate: vi.fn(), setApplicationMenu: vi.fn() },
  net: { fetch: (url: string, init?: RequestInit) => fetchMock(url, init) },
}));

vi.mock("node:child_process", () => ({
  execFile: (_file: string, _args: string[], done: (err: null, stdout: string, stderr: string) => void) =>
    done(null, "", "TeamIdentifier=ABCDE12345\n"),
}));

const { checkForUpdate, currentUpdate, downloadUpdate, downloadZip, handleUpdateIpc, installUpdate, onUpdateChange, removeUpdateDownload, startUpdater } =
  await import("../src/main/updater");

const hostedFeed = `/api/desktop/darwin/${process.arch}/squirrel/update?version=1.2.3`;
const zipUrl = "https://updates.example.test/Skynet-1.2.4.zip";

/** A body that sends `chunks` chunks of 100 bytes, and then ends only when `end` is true. */
function chunkedBody(chunks: number, end = true): ReadableStream<Uint8Array> {
  let sent = 0;
  return new ReadableStream({
    pull(controller) {
      if (sent < chunks) {
        sent += 1;
        controller.enqueue(new Uint8Array(100));
      } else if (end) {
        controller.close();
      } else {
        return new Promise(() => {});
      }
    },
  });
}

/** Answer the feed with a newer build, and the zip with `zip`. */
function serveUpdate(zip: () => Response): void {
  fetchMock.mockImplementation(async (url) =>
    url.includes(hostedFeed) ? Response.json({ url: zipUrl, name: "1.2.4", notes: "- Faster start" }) : zip(),
  );
}

/** The handler that the last startUpdater registered for an autoUpdater event. */
function updaterHandler(event: string): (...args: unknown[]) => void {
  const call = onUpdater.mock.calls.findLast(([name]) => name === event);
  if (!call) throw new Error(`no ${event} handler`);
  return call[1];
}

/** Start the updater and wait for the found build. */
async function findUpdate(): Promise<void> {
  vi.stubEnv("SKYNET_DESKTOP_NO_UPDATE", "");
  await startUpdater(() => {}, "/nonexistent-resources", () => {}, "darwin");
  await vi.waitFor(() => expect(currentUpdate()?.state).toEqual({ kind: "available", version: "1.2.4" }));
}

/** Download the found build, wait until Squirrel gets the loopback feed, and return the feed URL and temp folder. */
async function downloadToSquirrel(): Promise<{ feed: string; dir: string }> {
  const mkdtemp = vi.spyOn(fs, "mkdtempSync");
  serveUpdate(() => new Response(new Uint8Array(1000), { headers: { "content-length": "1000" } }));
  await findUpdate();
  downloadUpdate();
  await vi.waitFor(() => expect(checkForUpdates).toHaveBeenCalledTimes(1));
  const dir = String(mkdtemp.mock.results[0].value);
  mkdtemp.mockRestore();
  return { feed: setFeedURL.mock.calls[0][0].url as string, dir };
}

describe("downloadZip", () => {
  it("fails when no byte arrives for the idle time", async () => {
    fetchMock.mockResolvedValueOnce(new Response(chunkedBody(1, false)));
    const file = `${fs.mkdtempSync(path.join(os.tmpdir(), "skynet-zip-test-"))}/update.zip`;
    await expect(downloadZip(zipUrl, file, () => {}, 50)).rejects.toThrow("the download stalled");
    fs.rmSync(path.dirname(file), { recursive: true, force: true });
  });
});

describe("startUpdater", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.clearAllMocks();
  });

  it("installs nothing while no update is ready", () => {
    installUpdate();
    expect(quitAndInstall).not.toHaveBeenCalled();
    expect(currentUpdate()).toBeNull();
  });

  it("reads the hosted feed itself, and HTTP 204 means no update", async () => {
    vi.stubEnv("SKYNET_DESKTOP_NO_UPDATE", "");
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));
    await startUpdater(() => {}, "/nonexistent-resources", () => {}, "darwin");
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(fetchMock.mock.calls[0][0]).toContain(hostedFeed);
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(setFeedURL).not.toHaveBeenCalled();
    expect(checkForUpdates).not.toHaveBeenCalled();
    expect(currentUpdate()).toMatchObject({ state: { kind: "current" }, version: "1.2.3", checkedAt: expect.any(Number) });
  });

  it("does not ask the feed when the policy turns the updates off, and tells the page who did it", async () => {
    vi.stubEnv("SKYNET_DESKTOP_NO_UPDATE", "");
    const shown = vi.fn();
    onUpdateChange(shown);
    await startUpdater(() => {}, "/nonexistent-resources", () => {}, "darwin", async () => ({ reason: "Acme manages the updates of this app", managedBy: "Acme" }));
    checkForUpdate();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(currentUpdate()).toMatchObject({ state: { kind: "current" }, version: "1.2.3", managedBy: "Acme" });
    expect(shown).toHaveBeenLastCalledWith(currentUpdate());
    onUpdateChange(() => {});
    await startUpdater(() => {}, "/nonexistent-resources", () => {}, "darwin", async () => ({ reason: "the policy cannot be used", managedBy: null }));
    expect(fetchMock).not.toHaveBeenCalled();
    expect(currentUpdate()).toBeNull();
  });

  it("waits for the user before it downloads a newer build", async () => {
    serveUpdate(() => new Response(null, { status: 500 }));
    await findUpdate();
    expect(currentUpdate()).toMatchObject({ notes: ["Faster start"], channel: null, checkedAt: expect.any(Number) });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(showMessageBox).not.toHaveBeenCalled();
  });

  it("a failed check says so, and a new check runs", async () => {
    vi.stubEnv("SKYNET_DESKTOP_NO_UPDATE", "");
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 500 }));
    await startUpdater(() => {}, "/nonexistent-resources", () => {}, "darwin");
    await vi.waitFor(() => expect(currentUpdate()?.state).toEqual({ kind: "failed", version: null, step: "check" }));
    serveUpdate(() => new Response(null, { status: 500 }));
    checkForUpdate();
    await vi.waitFor(() => expect(currentUpdate()?.state.kind).toBe("available"));
  });

  it("downloads a newer build, then gives Squirrel only the loopback feed", async () => {
    await downloadToSquirrel();
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      expect.stringContaining(hostedFeed),
      "https://updates.example.test/Skynet-1.2.4.zip",
    ]);
    expect(setFeedURL).toHaveBeenCalledTimes(1);
    const [options] = setFeedURL.mock.calls[0];
    expect(options).toEqual({ url: expect.stringMatching(/^http:\/\/127\.0\.0\.1:\d+\/[0-9a-f]{32}\/feed$/) });
    expect(options).not.toHaveProperty("serverType");
  });

  it("always sends the last progress, also inside the throttle interval", async () => {
    const sent = vi.fn();
    serveUpdate(() => new Response(chunkedBody(5), { headers: { "content-length": "500" } }));
    await findUpdate();
    onUpdateChange(sent);
    downloadUpdate();
    await vi.waitFor(() => expect(checkForUpdates).toHaveBeenCalledTimes(1));
    expect(sent.mock.calls.length).toBeLessThan(7);
    expect(sent).toHaveBeenLastCalledWith(
      expect.objectContaining({
        state: { kind: "downloading", version: "1.2.4", progress: { received: 500, total: 500, secondsLeft: null } },
      }),
    );
    onUpdateChange(() => {});
  });

  it.each([200, 500])("a download that the user starts during a new check runs after it (HTTP %i)", async (status) => {
    serveUpdate(() => new Response(new Uint8Array(10)));
    await findUpdate();
    let answer = (_response: Response) => {};
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => (answer = resolve)));
    checkForUpdate();
    expect(currentUpdate()?.state.kind).toBe("available");
    downloadUpdate();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    answer(status === 200 ? Response.json({ url: `${zipUrl}?new`, name: "1.2.5", notes: "" }) : new Response(null, { status }));
    await vi.waitFor(() => expect(checkForUpdates).toHaveBeenCalledTimes(1));
    expect(currentUpdate()?.state).toMatchObject({ kind: "downloading", version: status === 200 ? "1.2.5" : "1.2.4" });
    expect(fetchMock.mock.calls[2][0]).toBe(status === 200 ? `${zipUrl}?new` : zipUrl);
    removeUpdateDownload();
  });

  it("a failed download keeps the version for a new try and removes the temp folder", async () => {
    const mkdtemp = vi.spyOn(fs, "mkdtempSync");
    serveUpdate(() => new Response(null, { status: 500 }));
    await findUpdate();
    downloadUpdate();
    await vi.waitFor(() => expect(mkdtemp).toHaveBeenCalledTimes(1));
    const dir = String(mkdtemp.mock.results[0].value);
    mkdtemp.mockRestore();
    await vi.waitFor(() => expect(fs.existsSync(dir)).toBe(false));
    await vi.waitFor(() => expect(currentUpdate()?.state).toEqual({ kind: "failed", version: "1.2.4", step: "download" }));
    expect(checkForUpdates).not.toHaveBeenCalled();
    serveUpdate(() => new Response(new Uint8Array(10)));
    downloadUpdate();
    await vi.waitFor(() => expect(checkForUpdates).toHaveBeenCalledTimes(1));
  });

  it("a Squirrel error closes the loopback server and removes the temp folder", async () => {
    const { feed, dir } = await downloadToSquirrel();
    expect((await fetch(feed)).status).toBe(200);
    expect(currentUpdate()?.state.kind).toBe("downloading");
    updaterHandler("error")(new Error("signature check failed"));
    expect(fs.existsSync(dir)).toBe(false);
    expect(currentUpdate()?.state).toEqual({ kind: "failed", version: "1.2.4", step: "download" });
    await expect(fetch(feed)).rejects.toThrow();
  });

  it("update-downloaded makes the update ready, cleans up, and the button installs it", async () => {
    const { feed, dir } = await downloadToSquirrel();
    updaterHandler("update-downloaded")({}, "", "1.2.4");
    expect(currentUpdate()?.state).toEqual({ kind: "ready", version: "1.2.4" });
    expect(fs.existsSync(dir)).toBe(false);
    await expect(fetch(feed)).rejects.toThrow();
    installUpdate();
    expect(quitAndInstall).toHaveBeenCalledTimes(1);
    expect(currentUpdate()?.state.kind).toBe("installing");
    updaterHandler("error")(new Error("the install failed"));
    expect(currentUpdate()?.state).toEqual({ kind: "failed", version: "1.2.4", step: "install" });
    installUpdate();
    expect(quitAndInstall).toHaveBeenCalledTimes(2);
  });

  it("update-not-available resets the state, so the hourly check runs again", async () => {
    const { feed, dir } = await downloadToSquirrel();
    updaterHandler("update-not-available")();
    expect(currentUpdate()?.state).toEqual({ kind: "failed", version: "1.2.4", step: "download" });
    expect(fs.existsSync(dir)).toBe(false);
    await expect(fetch(feed)).rejects.toThrow();
  });

  it("a quit during the download removes the temp folder", async () => {
    const { dir } = await downloadToSquirrel();
    removeUpdateDownload();
    expect(fs.existsSync(dir)).toBe(false);
  });

  it("only the app page reads the update state or starts the install", async () => {
    await downloadToSquirrel();
    updaterHandler("update-downloaded")({}, "", "1.2.4");
    const handlers = new Map<string, (event: unknown) => unknown>();
    const ipc = { handle: (channel: string, fn: (event: unknown) => unknown) => void handlers.set(channel, fn) };
    const page = {};
    handleUpdateIpc(ipc as never, (event) => event === page);
    const call = (channel: string, event: unknown) => handlers.get(channel)?.(event);
    const other = {};
    expect(call("updates:state", other)).toBeNull();
    for (const step of ["check", "download", "install"]) call(`updates:${step}`, other);
    expect(quitAndInstall).not.toHaveBeenCalled();
    expect(call("updates:state", page)).toMatchObject({ state: { kind: "ready" } });
    call("updates:install", page);
    expect(quitAndInstall).toHaveBeenCalledTimes(1);
  });
});
