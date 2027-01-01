import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import en from "../src/renderer/locales/en.json";

type Listener = (...args: unknown[]) => void;

const { windows, openExternal, FakeWindow } = vi.hoisted(() => {
  const windows: InstanceType<typeof FakeWindow>[] = [];
  class FakeWindow {
    handlers: Record<string, Listener> = {};
    pageHandlers: Record<string, Listener> = {};
    openHandler: (details: { url: string }) => unknown = () => undefined;
    show = vi.fn();
    focus = vi.fn();
    loadFile = vi.fn(async (_file: string, _options: { query: Record<string, string> }) => {});
    webContents = {
      on: (name: string, fn: Listener) => (this.pageHandlers[name] = fn),
      setWindowOpenHandler: (fn: (details: { url: string }) => unknown) => (this.openHandler = fn),
    };
    constructor(readonly options: Electron.BrowserWindowConstructorOptions) {
      windows.push(this);
    }
    on(name: string, fn: Listener) {
      this.handlers[name] = fn;
    }
    once(name: string, fn: Listener) {
      this.handlers[name] = fn;
    }
    destroy() {
      this.handlers.closed();
    }
  }
  return { windows, openExternal: vi.fn(async (_url: string) => {}), FakeWindow };
});

vi.mock("electron", () => ({
  app: { name: "Skynet" },
  BrowserWindow: FakeWindow,
  nativeTheme: { shouldUseDarkColors: false },
  shell: { openExternal },
}));

const { aboutTarget, closeAbout, readBuildInfo, showAbout } = await import("../src/main/about");

const BUILD = { version: "0.1.0", commit: "a26bf4", builtAt: 1766448000000 };
const DOCS = "https://skynetml.com/docs";

describe("readBuildInfo", () => {
  let dir: string;
  beforeEach(() => {
    dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-about-"));
  });
  afterEach(() => fs.rmSync(dir, { recursive: true, force: true }));

  const read = (text: string) => {
    const file = path.join(dir, "bundle-id.txt");
    fs.writeFileSync(file, text);
    return readBuildInfo(file, "0.1.0");
  };

  it("reads the short commit and the build time", () => {
    expect(read("0.1.0-a26bf4422abc-1766448000000\n")).toEqual(BUILD);
    expect(read("0.1.0-beta.1-a26bf4422abc-1766448000000\n")).toEqual(BUILD);
  });

  it("shows no commit for a build without git", () => {
    expect(read("0.1.0-nogit-1766448000000\n")).toEqual({ ...BUILD, commit: "" });
  });

  it("falls back to the version for a bad or missing file", () => {
    const fallback = { version: "0.1.0", commit: "", builtAt: null };
    for (const text of ["", "garbage", "0.1.0-a26bf4422abc", "0.1.0-a26bf4422abc-99999999999999999999", "0.1.0-<b>-1766448000000"]) {
      expect(read(text)).toEqual(fallback);
    }
    expect(readBuildInfo(path.join(dir, "missing.txt"), "0.1.0")).toEqual(fallback);
  });
});

describe("aboutTarget", () => {
  it("opens only the docs and the support mail", () => {
    expect(aboutTarget("skynet-about:help", BUILD, DOCS, "darwin")).toBe(DOCS);
    expect(aboutTarget("skynet-about:support", BUILD, DOCS, "darwin")).toBe(
      "mailto:support@skynetml.com?subject=Skynet%20for%20Mac%20support%20(version%200.1.0%20a26bf4)",
    );
    expect(aboutTarget("skynet-about:support", { ...BUILD, commit: "" }, DOCS, "darwin")).toContain("(version%200.1.0)");
  });

  it("refuses every other URL", () => {
    for (const url of ["https://example.com/", DOCS, "mailto:x@example.com", "file:///etc/hosts", "skynet-about:help?x", "skynet-about:other", "javascript:alert(1)", ""]) {
      expect(aboutTarget(url, BUILD, DOCS, "darwin")).toBeNull();
    }
  });
});

describe("showAbout", () => {
  afterEach(() => {
    closeAbout();
    windows.length = 0;
    openExternal.mockClear();
  });

  it("keeps one window, and opens a new one after it closes", () => {
    showAbout(BUILD, DOCS, "darwin");
    showAbout(BUILD, DOCS, "darwin");
    expect(windows).toHaveLength(1);
    expect(windows[0].focus).toHaveBeenCalledOnce();
    closeAbout();
    showAbout(BUILD, DOCS, "darwin");
    expect(windows).toHaveLength(2);
  });

  it("closes nothing when no window is open", () => {
    expect(() => closeAbout()).not.toThrow();
  });

  it("keeps the app's own name in the title", () => {
    showAbout(BUILD, DOCS, "darwin");
    const event = { preventDefault: vi.fn() };
    windows[0].handlers["page-title-updated"](event);
    expect(windows[0].options.title).toBe("About Skynet");
    expect(event.preventDefault).toHaveBeenCalledOnce();
  });

  it("is sandboxed and has no preload", () => {
    showAbout(BUILD, DOCS, "darwin");
    expect(windows[0].options.webPreferences).toEqual({ contextIsolation: true, sandbox: true, nodeIntegration: false });
  });

  it("blocks every navigation and new window, and opens only the known actions outside", () => {
    showAbout(BUILD, DOCS, "darwin");
    const navigate = (url: string) => {
      const event = { preventDefault: vi.fn() };
      windows[0].pageHandlers["will-navigate"](event, url);
      expect(event.preventDefault).toHaveBeenCalledOnce();
    };
    navigate("https://example.com/");
    navigate("file:///etc/hosts");
    expect(openExternal).not.toHaveBeenCalled();
    navigate("skynet-about:help");
    expect(openExternal).toHaveBeenLastCalledWith(DOCS);
    navigate("skynet-about:support");
    expect(openExternal.mock.lastCall?.[0]).toMatch(/^mailto:support@skynetml\.com\?/);
    expect(windows[0].openHandler({ url: "skynet-about:help" })).toEqual({ action: "deny" });
    expect(openExternal).toHaveBeenCalledTimes(2);
  });

  it("passes the build to the page, without a time when there is none", () => {
    showAbout(BUILD, DOCS, "darwin");
    expect(windows[0].loadFile.mock.calls[0][1]).toEqual({ query: { version: "0.1.0", commit: "a26bf4", builtAt: "1766448000000" } });
    closeAbout();
    showAbout({ version: "0.1.0", commit: "", builtAt: null }, DOCS, "darwin");
    expect(windows[1].loadFile.mock.calls[0][1]).toEqual({ query: { version: "0.1.0", commit: "" } });
  });
});

describe("on Windows", () => {
  afterEach(() => {
    closeAbout();
    windows.length = 0;
  });

  it("names Windows in the support mail", () => {
    expect(aboutTarget("skynet-about:support", BUILD, DOCS, "win32")).toBe(
      "mailto:support@skynetml.com?subject=Skynet%20for%20Windows%20support%20(version%200.1.0%20a26bf4)",
    );
  });

  it("names Linux in the support mail and on the page", () => {
    expect(aboutTarget("skynet-about:support", BUILD, DOCS, "linux")).toContain("Skynet%20for%20Linux%20support");
    showAbout(BUILD, DOCS, "linux");
    expect(windows[0].loadFile.mock.calls[0][1]).toMatchObject({ hash: "linux" });
  });

  it("opens the page with the Windows name and draws the window buttons over it", () => {
    showAbout(BUILD, DOCS, "win32");
    expect(windows[0].loadFile.mock.calls[0][1]).toEqual({
      query: { version: "0.1.0", commit: "a26bf4", builtAt: "1766448000000" },
      hash: "windows",
    });
    expect(windows[0].options).toMatchObject({ titleBarStyle: "hidden", titleBarOverlay: { symbolColor: "#1d1b1b" } });
  });
});

describe("about page", () => {
  const renderer = path.join(__dirname, "..", "src", "renderer");
  const html = fs.readFileSync(path.join(renderer, "about.html"), "utf8");
  const css = fs.readFileSync(path.join(renderer, "about.css"), "utf8");
  const onboardingCss = fs.readFileSync(path.join(renderer, "onboarding.css"), "utf8");

  it("has a strict CSP and only the two known links", () => {
    const csp = /http-equiv="Content-Security-Policy"\s+content="([^"]+)"/.exec(html)?.[1];
    expect(csp).toBe("default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'");
    const links = [...html.matchAll(/<a [^>]*href="([^"]+)"/g)].map((m) => m[1]);
    expect(links).toEqual(["skynet-about:help", "skynet-about:support"]);
    for (const link of links) expect(aboutTarget(link, BUILD, DOCS, "darwin")).not.toBeNull();
  });

  it("shows one system name: Mac, or Windows or Linux when that id is the target", () => {
    expect(html).toContain('<span class="mac">for Mac</span><span id="windows">for Windows</span><span id="linux">for Linux</span>');
    expect(css).toMatch(/#windows:not\(:target\),\s*#linux:not\(:target\),\s*\.mac:has\(~ :target\) \{\s*display: none;/);
  });

  it("has every locale key it reads", () => {
    const keys = [...html.matchAll(/data-i18n="([^"]+)"/g)].map((m) => m[1]);
    expect(keys).toEqual(["about.help", "about.support"]);
    expect([...keys, "about.version"].filter((key) => !(key in en))).toEqual([]);
  });

  it("uses the onboarding colours in light and dark", () => {
    // The first :root block is light and the second one is dark, in both files.
    const tokens = (text: string) =>
      [...text.matchAll(/:root \{([^}]+)\}/g)].slice(0, 2).map((block) => Object.fromEntries([...block[1].matchAll(/(--[\w-]+): (#\w+);/g)].map((m) => [m[1], m[2]])));
    const about = tokens(css);
    const onboarding = tokens(onboardingCss);
    expect(about).toHaveLength(2);
    about.forEach((theme, i) => {
      expect(Object.keys(theme).length).toBeGreaterThan(5);
      expect(onboarding[i]).toMatchObject(theme);
    });
  });
});
