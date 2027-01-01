import { describe, expect, it, vi } from "vitest";

const appOn = vi.fn();
const ipcOn = vi.fn();
const fromId = vi.fn();
const fakeSession = {
  setPermissionRequestHandler: vi.fn(),
  setPermissionCheckHandler: vi.fn(),
  setDevicePermissionHandler: vi.fn(),
  on: vi.fn(),
  webRequest: { onBeforeRequest: vi.fn() },
};
const fromPartition = vi.fn(() => fakeSession);

vi.mock("electron", () => ({
  app: { on: appOn },
  ipcMain: { on: ipcOn },
  session: { fromPartition },
  webContents: { fromId },
}));

const { USERCONTENT_PARTITION, connectTarget, hardenSession, hardenWebview, isAllowedRequest, isUsercontentUrl, setupUsercontent } = await import(
  "../src/main/usercontent"
);

const SRC = "https://0123abcd.skynetusercontent.com/";

describe("isUsercontentUrl", () => {
  it("accepts only https pages on the sandbox domain", () => {
    expect(isUsercontentUrl(SRC, false)).toBe(true);
    expect(isUsercontentUrl("https://0123abcd.staging.skynetusercontent.com/", false)).toBe(true);
    for (const raw of [
      "http://0123abcd.skynetusercontent.com/",
      "https://skynetusercontent.com.evil.example/",
      "https://evilskynetusercontent.com/",
      "https://0123abcd.skynetusercontent.com:8443/",
      "https://user:pw@0123abcd.skynetusercontent.com/",
      "https://skynetml.com/",
      "not a url",
      "",
    ]) {
      expect(isUsercontentUrl(raw, false)).toBe(false);
    }
  });

  it("accepts the local host page server only in development", () => {
    expect(isUsercontentUrl("http://0123abcd.localhost:3100/", true)).toBe(true);
    expect(isUsercontentUrl("http://0123abcd.localhost:3100/", false)).toBe(false);
    expect(isUsercontentUrl("http://127.0.0.1:3100/", true)).toBe(false);
    expect(isUsercontentUrl("http://0123abcd.localhost:3000/", true)).toBe(false);
  });
});

describe("isAllowedRequest", () => {
  it("allows only about, blob, data and https", () => {
    for (const raw of ["about:blank", "about:srcdoc", "blob:https://x.test/1", "data:text/plain,x", "https://cdn.example.com/a.js"]) {
      expect(isAllowedRequest(raw, false)).toBe(true);
    }
    for (const raw of ["http://example.com/", "ws://example.com/", "wss://example.com/", "file:///etc/passwd", "skynet://open", "javascript:1", "nope"]) {
      expect(isAllowedRequest(raw, false)).toBe(false);
    }
    expect(isAllowedRequest("http://0123abcd.localhost:3100/host.mjs", true)).toBe(true);
    expect(isAllowedRequest("http://example.com/", true)).toBe(false);
  });
});

describe("hardenWebview", () => {
  it("forces a locked-down page with the main process's own preload", () => {
    const prefs: Electron.WebPreferences = {
      preload: "/evil.js",
      nodeIntegration: true,
      contextIsolation: false,
      sandbox: false,
      webviewTag: true,
      plugins: true,
      webSecurity: false,
      enableBlinkFeatures: "X",
    };
    const params: Record<string, string> = { src: SRC, partition: USERCONTENT_PARTITION, allowpopups: "true" };
    expect(hardenWebview(prefs, params, "/app/preload/usercontent.js", false)).toBe(true);
    expect(prefs).toMatchObject({
      preload: "/app/preload/usercontent.js",
      partition: USERCONTENT_PARTITION,
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      nodeIntegrationInSubFrames: false,
      webviewTag: false,
      plugins: false,
      disableDialogs: true,
      webSecurity: true,
    });
    expect(prefs.enableBlinkFeatures).toBeUndefined();
    expect(params.allowpopups).toBeUndefined();
  });

  it("refuses another partition or a page outside the sandbox domain", () => {
    expect(hardenWebview({}, { src: SRC, partition: "persist:other" }, "/p.js", false)).toBe(false);
    expect(hardenWebview({}, { src: SRC }, "/p.js", false)).toBe(false);
    expect(hardenWebview({}, { src: "https://skynetml.com/", partition: USERCONTENT_PARTITION }, "/p.js", false)).toBe(false);
    expect(hardenWebview({}, { partition: USERCONTENT_PARTITION }, "/p.js", false)).toBe(false);
  });
});

describe("hardenSession", () => {
  it("denies every permission, cancels downloads and blocks other schemes", () => {
    hardenSession(fakeSession as never, false);
    const request = fakeSession.setPermissionRequestHandler.mock.calls.at(-1)![0];
    for (const permission of ["media", "geolocation", "notifications", "clipboard-read", "fullscreen", "openExternal"]) {
      const callback = vi.fn();
      request({}, permission, callback, {});
      expect(callback).toHaveBeenCalledWith(false);
    }
    expect(fakeSession.setPermissionCheckHandler.mock.calls.at(-1)![0]()).toBe(false);
    expect(fakeSession.setDevicePermissionHandler.mock.calls.at(-1)![0]()).toBe(false);
    const [name, onDownload] = fakeSession.on.mock.calls.at(-1)!;
    expect(name).toBe("will-download");
    const event = { preventDefault: vi.fn() };
    const item = { cancel: vi.fn() };
    onDownload(event, item);
    expect(event.preventDefault).toHaveBeenCalled();
    expect(item.cancel).toHaveBeenCalled();
    const onRequest = fakeSession.webRequest.onBeforeRequest.mock.calls.at(-1)![0];
    const callback = vi.fn();
    onRequest({ url: "file:///etc/passwd" }, callback);
    onRequest({ url: "https://cdn.example.com/a.js" }, callback);
    expect(callback.mock.calls).toEqual([[{ cancel: true }], [{ cancel: false }]]);
  });
});

/** A fake webview page. */
function guest(over: Partial<Record<string, unknown>> = {}) {
  return { isDestroyed: () => false, getURL: () => SRC, postMessage: vi.fn(), ...over };
}

describe("connectTarget", () => {
  it("gives the port only to a chart webview of the app window", () => {
    const host = {} as never;
    const ses = fakeSession as never;
    const ok = guest({ hostWebContents: host, session: ses });
    expect(connectTarget(host, ok as never, ses, false)).toBe(ok);
    expect(connectTarget(host, undefined, ses, false)).toBeNull();
    expect(connectTarget(host, guest({ hostWebContents: {}, session: ses }) as never, ses, false)).toBeNull();
    expect(connectTarget(host, guest({ hostWebContents: host, session: {} }) as never, ses, false)).toBeNull();
    expect(connectTarget(host, guest({ hostWebContents: host, session: ses, getURL: () => "https://skynetml.com/" }) as never, ses, false)).toBeNull();
    expect(connectTarget(host, guest({ hostWebContents: host, session: ses, isDestroyed: () => true }) as never, ses, false)).toBeNull();
  });
});

describe("setupUsercontent", () => {
  const host = { id: 1 };
  let appSender = true;
  setupUsercontent({ isAppWindow: (contents) => (contents as unknown) === host, isAppSender: () => appSender, preload: "/app/preload/usercontent.js", dev: false });
  const [created, onCreated] = appOn.mock.calls.at(-1)!;
  const [channel, onConnect] = ipcOn.mock.calls.at(-1)!;
  const partitions = fromPartition.mock.calls.map((call) => call);

  it("uses the chart partition", () => {
    expect(partitions).toEqual([[USERCONTENT_PARTITION]]);
    expect(created).toBe("web-contents-created");
    expect(channel).toBe("usercontent:connect");
  });

  it("lets only the app window attach a chart webview", () => {
    const handlers = (contents: object) => {
      const on = vi.fn();
      onCreated({}, { ...contents, on });
      return Object.fromEntries(on.mock.calls) as Record<string, (...args: unknown[]) => void>;
    };
    const event = () => ({ preventDefault: vi.fn() });
    const good = { src: SRC, partition: USERCONTENT_PARTITION };
    // The handler compares the contents object itself, so call it with the host.
    const on = vi.fn();
    onCreated({}, Object.assign(host, { on }));
    const attach = Object.fromEntries(on.mock.calls)["will-attach-webview"] as (...args: unknown[]) => void;
    const allowed = event();
    attach(allowed, {}, { ...good });
    expect(allowed.preventDefault).not.toHaveBeenCalled();
    const otherSrc = event();
    attach(otherSrc, {}, { ...good, src: "https://evil.example/" });
    expect(otherSrc.preventDefault).toHaveBeenCalled();
    const otherContents = event();
    handlers({})["will-attach-webview"]!(otherContents, {}, { ...good });
    expect(otherContents.preventDefault).toHaveBeenCalled();
  });

  it("keeps an attached webview on the sandbox domain with no popups", () => {
    const on = vi.fn();
    onCreated({}, Object.assign(host, { on }));
    const didAttach = Object.fromEntries(on.mock.calls)["did-attach-webview"] as (...args: unknown[]) => void;
    const guestOn = vi.fn();
    const setWindowOpenHandler = vi.fn();
    didAttach({}, { on: guestOn, setWindowOpenHandler });
    expect(setWindowOpenHandler.mock.calls[0]![0]()).toEqual({ action: "deny" });
    const nav = Object.fromEntries(guestOn.mock.calls) as Record<string, (e: unknown) => void>;
    const away = { url: "https://evil.example/", isMainFrame: true, preventDefault: vi.fn() };
    nav["will-navigate"]!(away);
    nav["will-redirect"]!(away);
    expect(away.preventDefault).toHaveBeenCalledTimes(2);
    const stay = { url: SRC, isMainFrame: true, preventDefault: vi.fn() };
    nav["will-navigate"]!(stay);
    expect(stay.preventDefault).not.toHaveBeenCalled();
  });

  it("hands the app's port only to a checked chart webview", () => {
    const port = () => ({ close: vi.fn() });
    const target = guest({ hostWebContents: host, session: fakeSession });
    fromId.mockImplementation((id: number) => (id === 7 ? target : undefined));
    const good = port();
    onConnect({ sender: host, ports: [good] }, { guestId: 7 });
    expect(target.postMessage).toHaveBeenCalledWith("usercontent:port", null, [good]);
    expect(good.close).not.toHaveBeenCalled();
    const unknown = port();
    onConnect({ sender: host, ports: [unknown] }, { guestId: 8 });
    expect(unknown.close).toHaveBeenCalled();
    const badId = port();
    onConnect({ sender: host, ports: [badId] }, { guestId: "7" });
    expect(badId.close).toHaveBeenCalled();
    appSender = false;
    const notApp = port();
    onConnect({ sender: host, ports: [notApp] }, { guestId: 7 });
    expect(notApp.close).toHaveBeenCalled();
    expect(target.postMessage).toHaveBeenCalledTimes(1);
    appSender = true;
  });
});
