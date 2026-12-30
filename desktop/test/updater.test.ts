import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import http from "node:http";
import type { AddressInfo } from "node:net";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const electron = vi.hoisted(() => ({
  app: { isPackaged: false, name: "Skynet" },
  autoUpdater: { on: vi.fn(), setFeedURL: vi.fn(), checkForUpdates: vi.fn() },
  dialog: {},
  Menu: { buildFromTemplate: vi.fn((template: unknown) => template), setApplicationMenu: vi.fn(), getApplicationMenu: vi.fn() },
  net: { fetch: vi.fn((input: string, init?: RequestInit) => fetch(input, init)) },
  shell: { openExternal: vi.fn(async (_url: string) => {}) },
  webContents: { getFocusedWebContents: vi.fn(() => null) },
}));
vi.mock("electron", () => electron);

const { goInHistory, openMenuOnAlt, startUpdater, windowsMenuTemplate, appMenuTemplate, checkStep, downloadZip, feedUrl, nextUpdateStatus, secondsLeft, serveToSquirrel, hostedApiOrigin, readStamp, teamIdFromCodesign, updateOffReason } = await import("../src/main/updater");

describe("appMenuTemplate", () => {
  type Item = { role?: string; label?: string; click?: () => void; accelerator?: string; submenu?: Item[] };
  const check = vi.fn();
  const onAbout = vi.fn();
  const menu = (downloaded = false) => appMenuTemplate(downloaded, check, onAbout) as Item[];

  it("keeps the standard menus and app items", () => {
    // The Edit, View and Window roles bring undo, copy, paste, reload, zoom and full screen.
    expect(menu().slice(1).map((item) => item.role ?? item.label)).toEqual(["fileMenu", "editMenu", "viewMenu", "Go", "windowMenu"]);
    expect(menu()[0].submenu?.flatMap((item) => item.role ?? [])).toEqual(["services", "hide", "hideOthers", "unhide", "quit"]);
  });

  it("opens the Skynet About window from the first app item", () => {
    const first = menu()[0].submenu?.[0];
    expect(first?.label).toBe("About Skynet");
    first?.click?.();
    expect(onAbout).toHaveBeenCalledOnce();
    expect(check).not.toHaveBeenCalled();
  });

  it("shows the restart item only with a downloaded update", () => {
    const labels = (downloaded: boolean) => menu(downloaded)[0].submenu?.flatMap((item) => item.label ?? []);
    expect(labels(false)).toEqual(["About Skynet", "Check for Updates…"]);
    expect(labels(true)).toEqual(["About Skynet", "Restart to Update", "Check for Updates…"]);
  });

  it("adds no keyboard shortcut of its own", () => {
    expect(menu(true)[0].submenu?.filter((item) => item.accelerator)).toEqual([]);
  });
});

describe("windowsMenuTemplate", () => {
  type Item = { role?: string; label?: string; click?: () => void; submenu?: Item[] };

  it("has File, Edit, View and Help, and no Mac-only role", () => {
    const menu = windowsMenuTemplate(vi.fn(), vi.fn()) as Item[];
    expect(menu.map((item) => item.role ?? item.label)).toEqual(["fileMenu", "editMenu", "viewMenu", "Go", "Help"]);
    expect(menu[4].submenu?.map((item) => item.label)).toEqual(["Download the Newest Version…", undefined, "About Skynet"]);
    expect(menu.flatMap((item) => item.submenu ?? []).flatMap((item) => item.role ?? [])).toEqual(["minimize", "quit"]);
  });
});

describe("startUpdater on Windows", () => {
  let dir: string;
  beforeEach(() => {
    dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-updater-"));
    electron.app.isPackaged = true;
    vi.clearAllMocks();
  });
  afterEach(() => {
    electron.app.isPackaged = false;
    fs.rmSync(dir, { recursive: true, force: true });
  });

  const start = async () => {
    const onAbout = vi.fn();
    const log = vi.fn();
    const interval = vi.spyOn(globalThis, "setInterval");
    await startUpdater(log, dir, onAbout, "win32");
    expect(interval).not.toHaveBeenCalled();
    interval.mockRestore();
    const menu = electron.Menu.setApplicationMenu.mock.lastCall?.[0] as { submenu: { click: () => void }[] }[];
    return { log, onAbout, help: menu[4].submenu };
  };

  it("makes no request and never starts the system updater", async () => {
    const { log } = await start();
    expect(electron.net.fetch).not.toHaveBeenCalled();
    for (const fn of Object.values(electron.autoUpdater)) expect(fn).not.toHaveBeenCalled();
    expect(electron.shell.openExternal).not.toHaveBeenCalled();
    expect(log).toHaveBeenCalledExactlyOnceWith("updater off: the Windows app has no automatic updates");
  });

  it("opens the download page and the About window from Help", async () => {
    const { help, onAbout } = await start();
    help[0].click();
    expect(electron.shell.openExternal).toHaveBeenCalledExactlyOnceWith("https://skynetml.com/download");
    help[2].click();
    expect(onAbout).toHaveBeenCalledOnce();
    expect(electron.net.fetch).not.toHaveBeenCalled();
  });

  it("opens the staging download page in a staging build", async () => {
    fs.mkdirSync(path.join(dir, "backend", "core"), { recursive: true });
    fs.writeFileSync(path.join(dir, "backend", "core", "hosted_target.txt"), "staging\n");
    (await start()).help[0].click();
    expect(electron.shell.openExternal).toHaveBeenCalledExactlyOnceWith("https://staging.skynetml.com/download");
  });
});

describe("openMenuOnAlt", () => {
  type Key = { type: string; key: string; control?: boolean; shift?: boolean; meta?: boolean; isAutoRepeat?: boolean };
  const popup = vi.fn();

  const setup = () => {
    popup.mockClear();
    electron.Menu.getApplicationMenu.mockReturnValue({ popup });
    const page = new EventEmitter();
    const win = Object.assign(new EventEmitter(), { webContents: page });
    openMenuOnAlt(win as unknown as Electron.BrowserWindow);
    return {
      win,
      key: (input: Key) => page.emit("before-input-event", {}, input),
      mouse: (type: string) => page.emit("input-event", {}, { type }),
    };
  };
  const down = { type: "keyDown", key: "Alt" };
  const up = { type: "keyUp", key: "Alt" };

  it("opens the app menu below the title bar when Alt goes down and up alone", () => {
    const { win, key } = setup();
    key(down);
    key({ ...down, isAutoRepeat: true });
    expect(popup).not.toHaveBeenCalled();
    key(up);
    key(up);
    expect(popup).toHaveBeenCalledExactlyOnceWith({ window: win, x: 0, y: 40 });
  });

  it("stays closed after a shortcut, a click, or a window change", () => {
    const { win, key, mouse } = setup();
    // Alt+F, Alt+Shift (the Windows switch between English and Hebrew) in both orders, Alt+click, Alt+Tab.
    for (const between of [
      () => key({ type: "keyDown", key: "f" }),
      () => key({ type: "keyDown", key: "Shift" }),
      () => mouse("mouseDown"),
      () => mouse("mouseWheel"),
      () => win.emit("blur"),
    ]) {
      key(down);
      between();
      key(up);
    }
    key({ ...down, shift: true });
    key(up);
    expect(popup).not.toHaveBeenCalled();
  });
});

describe("updateOffReason", () => {
  it("runs on a packaged app with a Developer ID", () => {
    expect(updateOffReason({ isPackaged: true, env: {}, teamId: "ABCDE12345" })).toBeNull();
  });

  it("stays off for an unpackaged app", () => {
    expect(updateOffReason({ isPackaged: false, env: {}, teamId: "ABCDE12345" })).toBe("the app is not packaged");
  });

  it("stays off with the opt-out", () => {
    expect(updateOffReason({ isPackaged: true, env: { SKYNET_DESKTOP_NO_UPDATE: "1" }, teamId: "ABCDE12345" })).toBe(
      "SKYNET_DESKTOP_NO_UPDATE=1",
    );
  });

  it("stays off for an ad-hoc app", () => {
    expect(updateOffReason({ isPackaged: true, env: {}, teamId: null })).toBe("the app has no Developer ID signature");
  });
});

describe("checkStep", () => {
  const idle = { offReason: null, downloaded: false, checking: false, downloading: false };

  it("checks when no check runs", () => {
    expect(checkStep(idle)).toBe("check");
  });

  it("does not start a second check during a download", () => {
    expect(checkStep({ ...idle, checking: true, downloading: true })).toBe("downloading");
  });

  it("does not start a second check while one runs", () => {
    expect(checkStep({ ...idle, checking: true })).toBe("checking");
  });

  it("does not check again after a download", () => {
    expect(checkStep({ ...idle, downloaded: true })).toBe("downloaded");
  });

  it("does not check when the updater is off", () => {
    expect(checkStep({ ...idle, offReason: "the app is not packaged", checking: true })).toBe("off");
  });
});

describe("teamIdFromCodesign", () => {
  it("reads the Team ID of a Developer ID signature", () => {
    const out = "Executable=/Applications/Skynet.app/Contents/MacOS/Skynet\nIdentifier=com.skynetml.desktop\nTeamIdentifier=ABCDE12345\n";
    expect(teamIdFromCodesign(out)).toBe("ABCDE12345");
  });

  it("returns null for an ad-hoc signature", () => {
    expect(teamIdFromCodesign("Identifier=com.skynetml.desktop\nSignature=adhoc\nTeamIdentifier=not set\n")).toBeNull();
  });

  it("returns null when there is no Team ID", () => {
    expect(teamIdFromCodesign("code object is not signed at all\n")).toBeNull();
  });
});

describe("feed URL", () => {
  it("asks the production API without a stamp", () => {
    expect(feedUrl(hostedApiOrigin(null), "arm64", "0.2.0")).toBe(
      "https://api.skynetml.com/api/desktop/darwin/arm64/squirrel/update?version=0.2.0",
    );
  });

  it("asks the staging API for a staging build", () => {
    expect(hostedApiOrigin("staging\n")).toBe("https://api-staging.skynetml.com");
    expect(hostedApiOrigin("production")).toBe("https://api.skynetml.com");
  });
});

describe("readStamp", () => {
  let dir: string;

  beforeEach(() => {
    dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-updater-"));
  });

  afterEach(() => {
    fs.rmSync(dir, { recursive: true, force: true });
  });

  it("reads the stamp of the bundled backend", () => {
    fs.mkdirSync(path.join(dir, "backend", "core"), { recursive: true });
    fs.writeFileSync(path.join(dir, "backend", "core", "hosted_target.txt"), "staging\n");
    expect(readStamp(dir)).toBe("staging\n");
  });

  it("returns null without a stamp", () => {
    expect(readStamp(dir)).toBeNull();
  });
});

describe("nextUpdateStatus", () => {
  it("shows the download, then the ready button", () => {
    expect(nextUpdateStatus("none", "available")).toBe("downloading");
    expect(nextUpdateStatus("downloading", "downloaded")).toBe("ready");
  });

  it("installs only a ready update", () => {
    expect(nextUpdateStatus("ready", "install")).toBe("installing");
    expect(nextUpdateStatus("none", "install")).toBe("none");
    expect(nextUpdateStatus("downloading", "install")).toBe("downloading");
  });

  it("hides the button after a failed download", () => {
    expect(nextUpdateStatus("downloading", "error")).toBe("none");
  });

  it("keeps the ready update after a failed install or a failed later check", () => {
    expect(nextUpdateStatus("installing", "error")).toBe("ready");
    expect(nextUpdateStatus("ready", "error")).toBe("ready");
  });
});

describe("secondsLeft", () => {
  it("is unknown without a size or before one second", () => {
    expect(secondsLeft(10, null, 5000)).toBeNull();
    expect(secondsLeft(10, 100, 500)).toBeNull();
    expect(secondsLeft(0, 100, 5000)).toBeNull();
  });

  it("uses the average speed so far", () => {
    // 10 MB in 5 s is 2 MB/s, so 30 MB more take 15 s.
    expect(secondsLeft(10_000_000, 40_000_000, 5000)).toBe(15);
    expect(secondsLeft(40_000_000, 40_000_000, 5000)).toBe(0);
  });
});

describe("own download", () => {
  let dir: string;
  let server: http.Server;
  let base: string;
  const zip = Buffer.alloc(300_000, 7);

  beforeEach(async () => {
    dir = fs.mkdtempSync(path.join(os.tmpdir(), "updater-test-"));
    server = http.createServer((req, res) => {
      if (req.url === "/no-size") {
        res.writeHead(200);
        res.end(zip);
        return;
      }
      if (req.url === "/missing") {
        res.writeHead(403).end();
        return;
      }
      res.writeHead(200, { "content-length": zip.length });
      res.end(zip);
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  });

  afterEach(() => {
    server.close();
    fs.rmSync(dir, { recursive: true, force: true });
  });

  it("reports the bytes as they arrive and saves the zip", async () => {
    const file = path.join(dir, "update.zip");
    const seen: { received: number; total: number | null }[] = [];
    await downloadZip(`${base}/zip`, file, (p) => seen.push(p));
    expect(seen[0]).toEqual({ received: 0, total: zip.length, secondsLeft: null });
    expect(seen.at(-1)?.received).toBe(zip.length);
    expect(seen.every((p) => p.total === zip.length)).toBe(true);
    expect(fs.readFileSync(file).equals(zip)).toBe(true);
  });

  it("has no total when the server sends no size", async () => {
    const seen: { total: number | null }[] = [];
    await downloadZip(`${base}/no-size`, path.join(dir, "update.zip"), (p) => seen.push(p));
    expect(seen.every((p) => p.total === null)).toBe(true);
  });

  it("fails on an HTTP error", async () => {
    await expect(downloadZip(`${base}/missing`, path.join(dir, "update.zip"), () => {})).rejects.toThrow("HTTP 403");
  });

  it("serves Squirrel a feed that points at the local zip", async () => {
    const file = path.join(dir, "update.zip");
    fs.writeFileSync(file, zip);
    const served = await serveToSquirrel(file, { url: "https://s3.example/update.zip", name: "0.2.0" });
    try {
      expect(served.feed).toMatch(/^http:\/\/127\.0\.0\.1:\d+\/[0-9a-f]{32}\/feed$/);
      const feed = (await (await fetch(served.feed)).json()) as { url: string; name: string };
      expect(feed.name).toBe("0.2.0");
      expect(feed.url).toBe(served.feed.replace(/feed$/, "update.zip"));
      const body = Buffer.from(await (await fetch(feed.url)).arrayBuffer());
      expect(body.equals(zip)).toBe(true);
      const other = await fetch(served.feed.replace(/\/[0-9a-f]{32}\/feed$/, "/feed"));
      expect(other.status).toBe(404);
      fs.rmSync(file);
      expect((await fetch(feed.url)).status).toBe(404);
    } finally {
      served.close();
    }
  });
});

describe("goInHistory", () => {
  const at = (urls: string[], active: number) => {
    const goToOffset = vi.fn();
    const navigationHistory = {
      canGoToOffset: (step: number) => urls[active + step] !== undefined,
      getActiveIndex: () => active,
      getEntryAtIndex: (index: number) => ({ url: urls[index]!, title: "" }),
      goToOffset,
    };
    return { contents: { navigationHistory } as unknown as Parameters<typeof goInHistory>[0], goToOffset };
  };

  it("goes one page back and forward", () => {
    const { contents, goToOffset } = at(["http://127.0.0.1:3000/a", "http://127.0.0.1:3000/b", "http://127.0.0.1:3000/c"], 1);
    goInHistory(contents, -1);
    goInHistory(contents, 1);
    expect(goToOffset.mock.calls).toEqual([[-1], [1]]);
  });

  it("stays at an end, and never goes back to the sign-in page", () => {
    for (const urls of [["http://127.0.0.1:3000/a"], ["file:///onboarding.html", "http://127.0.0.1:3000/a"]]) {
      const { contents, goToOffset } = at(urls, urls.length - 1);
      goInHistory(contents, -1);
      expect(goToOffset).not.toHaveBeenCalled();
    }
    goInHistory(null, -1);
  });
});
