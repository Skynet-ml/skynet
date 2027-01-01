import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { UpdatesOff } from "../src/main/managed-policy";

const setFeedURL = vi.fn();
const checkForUpdates = vi.fn();
const quitAndInstall = vi.fn();
const showMessageBox = vi.fn(async (_options: { message: string; buttons: string[] }) => ({ response: 1 }));
const version = vi.hoisted(() => ({ running: "1.2.3" }));
const onUpdater = vi.fn<(event: string, handler: (...args: unknown[]) => void) => void>();
const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>();

vi.mock("electron", () => ({
  app: { isPackaged: true, name: "Skynet", getVersion: () => version.running },
  autoUpdater: { setFeedURL, checkForUpdates, quitAndInstall, on: onUpdater },
  dialog: { showMessageBox },
  Menu: { buildFromTemplate: vi.fn(), setApplicationMenu: vi.fn() },
  net: { fetch: (url: string, init?: RequestInit) => fetchMock(url, init) },
}));

vi.mock("node:child_process", () => ({
  execFile: (_file: string, _args: string[], done: (err: null, stdout: string, stderr: string) => void) =>
    done(null, "", "TeamIdentifier=ABCDE12345\n"),
}));

// mac-bundle.test.ts reads real zips. The zips of this file have no app.
const checkMacBundle = vi.fn<(file: string, version: string, running: string) => Promise<void>>(async () => {});
vi.mock("../src/main/mac-bundle", () => ({ checkMacBundle: (file: string, name: string, running: string) => checkMacBundle(file, name, running) }));

const { checkForUpdate, currentUpdate, downloadUpdate, downloadZip, handleUpdateIpc, installUpdate, onUpdateChange, removeUpdateDownload, savedChannel, setUpdateChannel, startUpdater } =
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
    expect(currentUpdate()).toMatchObject({ notes: ["Faster start"], channel: "stable", checkedAt: expect.any(Number) });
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
    const newer = () => Response.json({ url: `${zipUrl}?new`, name: "1.2.5", notes: "" });
    if (status === 200) fetchMock.mockImplementation(async (url) => (url.includes(hostedFeed) ? newer() : new Response(new Uint8Array(10))));
    answer(status === 200 ? newer() : new Response(null, { status }));
    await vi.waitFor(() => expect(checkForUpdates).toHaveBeenCalledTimes(1));
    expect(currentUpdate()?.state).toMatchObject({ kind: "downloading", version: status === 200 ? "1.2.5" : "1.2.4" });
    expect(fetchMock.mock.calls[3][0]).toBe(status === 200 ? `${zipUrl}?new` : zipUrl);
    removeUpdateDownload();
  });

  it("asks for a new link when the download starts, because a link ends after some minutes", async () => {
    let asked = 0;
    fetchMock.mockImplementation(async (url) =>
      url.includes(hostedFeed) ? Response.json({ url: `${zipUrl}?link=${(asked += 1)}`, name: asked === 1 ? "1.2.4" : "1.2.5", notes: "- Newer" }) : new Response(new Uint8Array(10)),
    );
    await findUpdate();
    downloadUpdate();
    await vi.waitFor(() => expect(checkForUpdates).toHaveBeenCalledTimes(1));
    expect(fetchMock.mock.lastCall![0]).toBe(`${zipUrl}?link=2`);
    expect(currentUpdate()).toMatchObject({ state: { kind: "downloading", version: "1.2.5" }, notes: ["Newer"] });
    removeUpdateDownload();
  });

  it("downloads nothing when the feed has no build any more", async () => {
    serveUpdate(() => new Response(new Uint8Array(10)));
    await findUpdate();
    fetchMock.mockImplementation(async () => new Response(null, { status: 204 }));
    downloadUpdate();
    await vi.waitFor(() => expect(currentUpdate()?.state).toEqual({ kind: "current" }));
    downloadUpdate();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    serveUpdate(() => new Response(null, { status: 500 }));
    checkForUpdate();
    await vi.waitFor(() => expect(currentUpdate()?.state.kind).toBe("available"));
  });

  it("starts no check and changes no channel while it asks for the new link", async () => {
    serveUpdate(() => new Response(new Uint8Array(10)));
    await findUpdate();
    let answer = (_response: Response) => {};
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => (answer = resolve)));
    downloadUpdate();
    downloadUpdate();
    checkForUpdate();
    setUpdateChannel("preview");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(currentUpdate()).toMatchObject({ state: { kind: "downloading", version: "1.2.4" }, channel: "stable" });
    answer(Response.json({ url: zipUrl, name: "1.2.4" }));
    await vi.waitFor(() => expect(checkForUpdates).toHaveBeenCalledTimes(1));
    expect(fetchMock).toHaveBeenCalledTimes(3);
    removeUpdateDownload();
  });

  it.each(["1.2.2", "1.2.3"])("the Mac refuses version %s of the same channel, which is not newer", async (name) => {
    vi.stubEnv("SKYNET_DESKTOP_NO_UPDATE", "");
    fetchMock.mockResolvedValueOnce(Response.json({ url: zipUrl, name }));
    await startUpdater(() => {}, "/nonexistent-resources", () => {}, "darwin");
    await vi.waitFor(() => expect(currentUpdate()?.state).toEqual({ kind: "failed", version: null, step: "check" }));
  });

  it("gives Squirrel nothing when the app in the download is not the version of the feed", async () => {
    serveUpdate(() => new Response(new Uint8Array(10)));
    await findUpdate();
    checkMacBundle.mockRejectedValueOnce(new Error("the download has version 1.2.2 and not 1.2.4"));
    downloadUpdate();
    await vi.waitFor(() => expect(currentUpdate()?.state).toEqual({ kind: "failed", version: "1.2.4", step: "download" }));
    expect(checkMacBundle).toHaveBeenCalledWith(expect.stringMatching(/update\.zip$/), "1.2.4", "1.2.3");
    expect(setFeedURL).not.toHaveBeenCalled();
    expect(checkForUpdates).not.toHaveBeenCalled();
    expect(fs.existsSync(path.dirname(checkMacBundle.mock.lastCall![0]))).toBe(false);
  });

  it("a quit goes on when the download cannot be removed", async () => {
    const { dir } = await downloadToSquirrel();
    const rmSync = vi.spyOn(fs, "rmSync").mockImplementationOnce(() => {
      throw Object.assign(new Error("not empty"), { code: "ENOTEMPTY" });
    });
    expect(() => removeUpdateDownload()).not.toThrow();
    expect(rmSync).toHaveBeenCalledWith(dir, expect.anything());
    rmSync.mockRestore();
    fs.rmSync(dir, { recursive: true, force: true });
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

describe("the update channel", () => {
  const PREVIEW = "1.3.0-preview.20270101.1";
  let dir = "";
  let file = "";
  beforeEach(() => {
    vi.stubEnv("SKYNET_DESKTOP_NO_UPDATE", "");
    dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-channel-"));
    file = path.join(dir, "update-channel");
    ownDatabase({ engine: 191, heads: ["c3"], revisions: ["a1", "b2", "c3"] });
  });
  afterEach(() => {
    version.running = "1.2.3";
    vi.unstubAllEnvs();
    vi.clearAllMocks();
    removeUpdateDownload();
    fs.rmSync(dir, { recursive: true, force: true });
  });
  const start = (policy: () => Promise<UpdatesOff | null> = async () => null) =>
    startUpdater(() => {}, dir, () => {}, "darwin", policy, file);
  const KNOWN = { engine: 191, revisions: ["a1", "b2", "c3"] };
  const ownDatabase = (own: object) => fs.writeFileSync(path.join(dir, "database.json"), JSON.stringify(own));
  const offer = (name: string, database: unknown = KNOWN) => Response.json({ url: zipUrl, name, database });
  const isPreview = (url: string) => new URL(url).searchParams.get("channel") === "preview";
  const serveBoth = () => fetchMock.mockImplementation(async (url) => offer(isPreview(url) ? PREVIEW : "1.2.4"));
  const noPreview = async () => ({ reason: "Acme turned off the preview versions", managedBy: "Acme", previewOnly: true });

  it("is the channel of the build until the user chooses, and a broken file is no choice", () => {
    expect(savedChannel(file, "1.2.3")).toBe("stable");
    expect(savedChannel(file, PREVIEW)).toBe("preview");
    fs.writeFileSync(file, "nightly");
    expect(savedChannel(file, PREVIEW)).toBe("preview");
    fs.writeFileSync(file, "stable\n");
    expect(savedChannel(file, PREVIEW)).toBe("stable");
  });

  it("a change is saved, drops the found build and asks the feed of the new channel", async () => {
    serveBoth();
    await start();
    await vi.waitFor(() => expect(currentUpdate()?.state).toEqual({ kind: "available", version: "1.2.4" }));
    setUpdateChannel("preview");
    expect(currentUpdate()).toMatchObject({ state: { kind: "checking" }, channel: "preview", checkedAt: null });
    await vi.waitFor(() => expect(currentUpdate()?.state).toEqual({ kind: "available", version: PREVIEW }));
    expect(fs.readFileSync(file, "utf8")).toBe("preview\n");
    setUpdateChannel("preview");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await start();
    expect(currentUpdate()?.channel).toBe("preview");
  });

  it.each(["offer", "failure"])("drops an %s that belongs to the old channel", async (kind) => {
    let answer = (_response: Response) => {};
    fetchMock.mockImplementation(async () => offer(PREVIEW));
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => (answer = resolve)));
    await start();
    setUpdateChannel("preview");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    answer(kind === "offer" ? offer("1.2.4") : new Response(null, { status: 500 }));
    await vi.waitFor(() => expect(currentUpdate()?.state).toEqual({ kind: "available", version: PREVIEW }));
  });

  it("offers no build of another channel, for example from an older server", async () => {
    fs.writeFileSync(file, "preview");
    fetchMock.mockImplementation(async () => offer("1.2.4"));
    await start();
    await vi.waitFor(() => expect(currentUpdate()).toMatchObject({ state: { kind: "current" }, checkedAt: expect.any(Number) }));
  });

  it("a preview app that moves to stable asks for an older build too, and gets it when that build knows the database", async () => {
    version.running = PREVIEW;
    fetchMock.mockImplementation(async (url) => (isPreview(url) ? new Response(null, { status: 204 }) : offer("1.2.4")));
    await start();
    await vi.waitFor(() => expect(currentUpdate()?.state.kind).toBe("current"));
    expect(fetchMock.mock.lastCall?.[0]).not.toContain("downgrade");
    setUpdateChannel("stable");
    await vi.waitFor(() => expect(currentUpdate()?.state).toEqual({ kind: "available", version: "1.2.4" }));
    expect(new URL(fetchMock.mock.lastCall![0]).searchParams.get("downgrade")).toBe("1");
  });

  it.each([
    ["the service has a newer database", { engine: 191, revisions: ["a1", "b2"] }, "database"],
    ["the chat engine has a newer database", { engine: 190, revisions: ["a1", "b2", "c3"] }, "database"],
    ["the release has no chat engine", { engine: null, revisions: ["a1", "b2", "c3"] }, "database"],
    ["the release says nothing about the database", null, "unknown"],
  ])("offers no other channel when %s, and says why", async (_when, database, reason) => {
    version.running = PREVIEW;
    fs.writeFileSync(file, "stable");
    fetchMock.mockImplementation(async () => offer("1.2.4", database));
    await start();
    await vi.waitFor(() => expect(currentUpdate()).toMatchObject({ state: { kind: "current" }, switchBlock: { version: "1.2.4", reason } }));
    downloadUpdate();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    setUpdateChannel("preview");
    expect(currentUpdate()?.switchBlock).toBeUndefined();
  });

  it("offers no other channel when this build does not know its own database", async () => {
    fs.rmSync(path.join(dir, "database.json"));
    fs.writeFileSync(file, "preview");
    fetchMock.mockImplementation(async () => offer(PREVIEW));
    await start();
    await vi.waitFor(() => expect(currentUpdate()?.switchBlock).toEqual({ version: PREVIEW, reason: "unknown" }));
  });

  it("does not change during a download, and keeps a build that is ready", async () => {
    serveUpdate(() => new Response(new Uint8Array(10)));
    await start();
    await vi.waitFor(() => expect(currentUpdate()?.state.kind).toBe("available"));
    downloadUpdate();
    setUpdateChannel("preview");
    expect(currentUpdate()?.channel).toBe("stable");
    expect(fs.existsSync(file)).toBe(false);
    await vi.waitFor(() => expect(checkForUpdates).toHaveBeenCalledTimes(1));
    updaterHandler("update-downloaded")({}, "", "1.2.4");
    setUpdateChannel("preview");
    expect(currentUpdate()).toMatchObject({ state: { kind: "ready", version: "1.2.4" }, channel: "preview" });
  });

  it("a choice that cannot be saved changes nothing", async () => {
    serveBoth();
    file = path.join(dir, "missing", "update-channel");
    await start();
    expect(() => setUpdateChannel("preview")).toThrow();
    expect(currentUpdate()?.channel).toBe("stable");
  });

  it("a policy without previews refuses them, and a preview app stays until its user chooses stable", async () => {
    serveBoth();
    await start(noPreview);
    setUpdateChannel("preview");
    expect(currentUpdate()).toMatchObject({ channel: "stable", previewOffBy: "Acme" });
    await vi.waitFor(() => expect(currentUpdate()?.state.kind).toBe("available"));
    fetchMock.mockClear();
    fs.writeFileSync(file, "preview");
    await start(noPreview);
    checkForUpdate();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(currentUpdate()).toMatchObject({ state: { kind: "current" }, channel: "preview" });
    setUpdateChannel("stable");
    await vi.waitFor(() => expect(currentUpdate()?.state).toEqual({ kind: "available", version: "1.2.4" }));
  });

  it("only the app page changes it, and only to a known channel", async () => {
    serveBoth();
    await start();
    const handlers = new Map<string, (event: unknown, channel: unknown) => unknown>();
    const page = {};
    handleUpdateIpc({ handle: (name: string, fn: never) => void handlers.set(name, fn) } as never, (event) => event === (page as never));
    const set = handlers.get("updates:set-channel")!;
    set({}, "preview");
    set(page, "nightly");
    expect(currentUpdate()?.channel).toBe("stable");
    set(page, "preview");
    expect(currentUpdate()?.channel).toBe("preview");
  });
});
