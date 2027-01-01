import fs from "node:fs";
import path from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { titleBarOptions } from "../src/main/theme";

const on = vi.fn();
vi.mock("electron", () => ({ contextBridge: { exposeInMainWorld: vi.fn() }, ipcRenderer: { on, send: vi.fn(), invoke: vi.fn() } }));

describe("titleBarOptions", () => {
  it("draws the Windows buttons in the text color of the theme", () => {
    expect(titleBarOptions("light", "win32")).toEqual({ titleBarStyle: "hidden", titleBarOverlay: { color: "#01000000", symbolColor: "#1d1b1b", height: 40 } });
    expect(titleBarOptions("dark", "win32")).toMatchObject({ titleBarOverlay: { symbolColor: "#f5ecea" } });
  });

  it("gives Linux the same buttons", () => {
    expect(titleBarOptions("dark", "linux")).toEqual(titleBarOptions("dark", "win32"));
  });

  it("keeps the macOS title bar", () => {
    expect(titleBarOptions("dark", "darwin")).toEqual({ titleBarStyle: "hiddenInset" });
  });
});

describe("the title bar mark on the web app", () => {
  const platform = process.platform;
  afterEach(() => {
    Object.defineProperty(process, "platform", { value: platform });
    vi.unstubAllGlobals();
    vi.resetModules();
    on.mockClear();
  });

  const load = async (value: NodeJS.Platform) => {
    Object.defineProperty(process, "platform", { value });
    const dataset: Record<string, string> = {};
    let ready = () => {};
    vi.stubGlobal("window", {
      location: { protocol: "https:", hostname: "skynetml.com" },
      addEventListener: (_name: string, fn: () => void) => (ready = fn),
    });
    vi.stubGlobal("document", { documentElement: { dataset, classList: { contains: () => false } } });
    vi.stubGlobal("MutationObserver", class { observe() {} });
    await import("../src/preload/index");
    ready();
    const inset = on.mock.calls.find(([name]) => name === "titlebar:inset")?.[1] as ((event: unknown, inset: boolean) => void) | undefined;
    return { dataset, inset };
  };

  it.each(["win32", "linux"] as const)("is constant on %s", async (system) => {
    const { dataset, inset } = await load(system);
    expect(dataset.desktopTitlebar).toBe("overlay");
    expect(inset).toBeUndefined();
  });

  it("follows the full screen on macOS", async () => {
    const { dataset, inset } = await load("darwin");
    expect(dataset.desktopTitlebar).toBe("inset");
    inset?.({}, false);
    expect(dataset.desktopTitlebar).toBeUndefined();
  });
});

describe("the room for the window buttons", () => {
  const css = fs.readFileSync(path.join(__dirname, "..", "..", "frontend", "src", "app", "globals.css"), "utf8");
  const overlay = [...css.matchAll(/html\[data-desktop-titlebar="overlay"\][^{]*\{[^}]*\}/g)].map((match) => match[0]).join("\n");

  it("is at both physical sides of the header, because the app language and not the page selects the side", () => {
    expect(overlay).toContain("--window-buttons-left: env(titlebar-area-x, 0px);");
    expect(overlay).toContain("--window-buttons-right: calc(100vw - env(titlebar-area-x, 0px) - env(titlebar-area-width, 100vw));");
    expect(overlay).toMatch(/:is\(\.app-shell-header, \.blog-header\) \{\s*padding-left: var\(--window-buttons-left\);\s*padding-right: calc\(var\(--window-buttons-right\) \+ 16px\);/);
    expect(overlay).not.toMatch(/padding-inline/);
  });

  it("keeps the app header's own left padding", () => {
    const shell = fs.readFileSync(path.join(__dirname, "..", "..", "frontend", "src", "shared", "layout", "app-shell.tsx"), "utf8");
    expect(shell).toMatch(/className="app-shell-header fixed [^"]*sm:px-4"/);
    expect(overlay).toMatch(/\.app-shell-header\.fixed \{\s*padding-left: calc\(var\(--window-buttons-left\) \+ 16px\);/);
  });

  it("covers the blog header, which stays at the top", () => {
    const blog = fs.readFileSync(path.join(__dirname, "..", "..", "frontend", "src", "features", "blog", "components", "blog-shell.tsx"), "utf8");
    expect(blog).toContain('<header className="blog-header ');
    expect(overlay).toMatch(/\.blog-header \{\s*position: sticky;\s*top: 0;/);
  });

  it("keeps the buttons of every panel and dialog above the header clickable", () => {
    const rule = /([^}]*)\{\s*-webkit-app-region: no-drag;/.exec(overlay)?.[1];
    for (const panel of [".app-shell-header", ".blog-header", ".fixed.inset-0", ".fixed.inset-y-0", '[data-slot="sheet-content"]', '[data-slot="dialog-content"]']) {
      expect(rule).toContain(panel);
    }
  });

  it("takes the Back and Forward gap from the side where those buttons are", () => {
    expect(overlay.match(/--titlebar-inset/g)).toHaveLength(2);
    expect(overlay).toMatch(/="overlay"\] \{\s*--titlebar-inset: var\(--window-buttons-left\);/);
    expect(overlay).toMatch(/\[dir="rtl"\] \{\s*--titlebar-inset: var\(--window-buttons-right\);/);
  });

  it("falls back to no room without window buttons", () => {
    expect(overlay).toContain("env(titlebar-area-x, 0px) - env(titlebar-area-width, 100vw)");
    expect(overlay).toContain("env(titlebar-area-height, 0px)");
  });
});
