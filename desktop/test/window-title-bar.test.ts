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

  it("is constant on Windows", async () => {
    const { dataset, inset } = await load("win32");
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

  it("is at the physical right of the header in both text directions", () => {
    expect(overlay).toMatch(/:is\(\.app-shell-header, \.blog-header\) \{\s*padding-right: calc\(var\(--window-buttons-width\) \+ 16px\);/);
    expect(overlay).not.toMatch(/padding-(left|inline)/);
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

  it("moves the Back and Forward gap only in RTL", () => {
    expect(overlay.match(/--titlebar-inset/g)).toHaveLength(1);
    expect(overlay).toMatch(/\[dir="rtl"\] \{\s*--titlebar-inset: var\(--window-buttons-width\);/);
  });

  it("falls back to no room without window buttons", () => {
    expect(overlay).toContain("env(titlebar-area-x, 0px) - env(titlebar-area-width, 100vw)");
    expect(overlay).toContain("env(titlebar-area-height, 0px)");
  });
});
