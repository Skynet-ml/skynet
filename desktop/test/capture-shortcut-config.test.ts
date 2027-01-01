import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it as test, vi } from "vitest";
import { captureConfigBinding } from "../src/main/capture-config-edit";
import { captureConfigPlace, CaptureShortcutConfig } from "../src/main/capture-shortcut-config";

// The files of niri and Hyprland exist only on Linux; a Mac has the same file calls.
const it = test.skipIf(process.platform === "win32");
let directory: string;
let file: string;
let setup: CaptureShortcutConfig;
const tools = {
  validateNiri: vi.fn<(path: string) => Promise<void>>(),
  hyprlandBindings:
    vi.fn<() => Promise<{ modmask: number; key: string; dispatcher: string; arg: string }[]>>(),
  reloadHyprland: vi.fn<() => Promise<void>>(),
};
const appId = "com.skynet.desktop";
const install = { operation: "install" } as const;
const target = () => ({ desktop: "niri" as const, path: file, appId });
beforeEach(async () => {
  directory = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), "skynet-capture-config-")));
  file = path.join(directory, "config.kdl");
  await fs.writeFile(file, "binds {\n    Mod+Q { quit; }\n}\n", { mode: 0o640 });
  tools.validateNiri.mockReset().mockResolvedValue(undefined);
  tools.hyprlandBindings.mockReset().mockResolvedValue([]);
  tools.reloadHyprland.mockReset().mockResolvedValue(undefined);
  setup = new CaptureShortcutConfig(os.homedir(), tools);
});
afterEach(async () => {
  await fs.rm(directory, { recursive: true, force: true });
});

it("reads without writing, then applies only the approved diff with a backup", async () => {
  const before = await fs.readFile(file, "utf8");
  const preview = await setup.preview(target(), install);
  expect(await fs.readFile(file, "utf8")).toBe(before);
  expect(await fs.readdir(directory)).toEqual(["config.kdl"]);
  expect(tools.validateNiri).not.toHaveBeenCalled();
  expect(preview.before).toBe(before);
  expect(preview.after).toContain("Ctrl+Shift+2");
  const applied = await setup.apply(preview.id, "niri");
  expect(await fs.readFile(file, "utf8")).toBe(preview.after);
  expect(await fs.readFile(applied.backupPath!, "utf8")).toBe(before);
  expect((await fs.stat(file)).mode & 0o777).toBe(0o640);
  expect(tools.validateNiri).toHaveBeenCalledOnce();
  await expect(setup.apply(preview.id, "niri")).rejects.toThrow("expired");
});

it("does not overwrite edits made after preview", async () => {
  const preview = await setup.preview(target(), install);
  await fs.appendFile(file, "// edited elsewhere\n");
  await expect(setup.apply(preview.id, "niri")).rejects.toThrow("changed");
  expect(await fs.readFile(file, "utf8")).toBe(preview.before + "// edited elsewhere\n");
  expect(await fs.readdir(directory)).toEqual(["config.kdl"]);
});

it("preserves symlink-managed dotfiles and identifies their actual target", async () => {
  const link = path.join(directory, "linked.kdl");
  await fs.symlink(file, link);
  const preview = await setup.preview({ ...target(), path: link }, install);
  expect(preview.path).toBe(link);
  expect(preview.resolvedPath).toBe(file);
  await setup.apply(preview.id, "niri");
  expect((await fs.lstat(link)).isSymbolicLink()).toBe(true);
  expect(await fs.readFile(link, "utf8")).toBe(preview.after);
});

it("applies a config selected through a symlink to its directory", async () => {
  const alias = path.join(directory, "config-directory");
  await fs.symlink(directory, alias);
  const selected = { ...target(), path: path.join(alias, "config.kdl") };
  const preview = await setup.preview(selected, install);
  await setup.apply(preview.id, "niri");
  expect(await fs.readFile(file, "utf8")).toBe(preview.after);
  expect(tools.validateNiri).toHaveBeenCalledOnce();
});

it("does not apply invalid niri configs", async () => {
  const preview = await setup.preview(target(), install);
  tools.validateNiri.mockRejectedValue(new Error("Invalid config"));
  await expect(setup.apply(preview.id, "niri")).rejects.toThrow("Invalid config");
  expect(await fs.readFile(file, "utf8")).toBe(preview.before);
  expect(await fs.readdir(directory)).toEqual(["config.kdl"]);
});

it.each(["preview", "apply"] as const)(
  "checks unchanged Hyprland .conf shortcuts for conflicts during %s",
  async (stage) => {
    const hypr = {
      ...target(),
      desktop: "hyprland" as const,
      path: path.join(directory, "hyprland.conf"),
    };
    const before = `${captureConfigBinding("hyprland", appId, "Ctrl+Shift+2")}\n`;
    await fs.writeFile(hypr.path, before);
    const ownBinding = {
      modmask: 5,
      key: "2",
      dispatcher: "global",
      arg: `${appId}:capture-window`,
    };
    tools.hyprlandBindings.mockResolvedValue([ownBinding]);
    const unchanged = await setup.preview(hypr, install);
    expect(unchanged.after).toBe(before);
    expect(await setup.apply(unchanged.id, "hyprland")).toEqual({
      backupPath: null,
      reloadFailed: false,
    });

    const preview = stage === "apply" ? await setup.preview(hypr, install) : undefined;
    tools.hyprlandBindings.mockResolvedValue([
      ownBinding,
      { modmask: 5, key: "2", dispatcher: "exec", arg: "kitty" },
    ]);
    await expect(
      preview ? setup.apply(preview.id, "hyprland") : setup.preview(hypr, install),
    ).rejects.toThrow("taken");
    expect(await fs.readFile(hypr.path, "utf8")).toBe(before);
    expect((await fs.readdir(directory)).sort()).toEqual(["config.kdl", "hyprland.conf"]);
    expect(tools.reloadHyprland).not.toHaveBeenCalled();
  },
);
it("detects conflicts in included niri configs without changing either file", async () => {
  await fs.appendFile(file, 'include "keys.kdl"\n');
  await fs.writeFile(path.join(directory, "keys.kdl"), "binds { Shift+Ctrl+2 { quit; } }");
  await expect(setup.preview(target(), install)).rejects.toThrow("taken");
  expect((await fs.readdir(directory)).sort()).toEqual(["config.kdl", "keys.kdl"]);
});

it("refuses a file that is not the user's own config", async () => {
  const defaults = path.join(directory, "omarchy", "default");
  await fs.mkdir(defaults, { recursive: true });
  await fs.writeFile(path.join(defaults, "a.conf"), "");
  await fs.writeFile(path.join(directory, "notes.txt"), "");
  await fs.writeFile(path.join(directory, "large.kdl"), "x".repeat(1024 * 1024 + 1));
  const at = (name: string, desktop: "niri" | "hyprland" = "niri") => setup.preview({ desktop, appId, path: path.join(directory, name) }, install);
  await expect(at("omarchy/default/a.conf", "hyprland")).rejects.toThrow("not-yours");
  await expect(at("notes.txt")).rejects.toThrow("file-kind");
  for (const name of ["large.kdl", "missing.kdl", "omarchy"]) await expect(at(name), name).rejects.toThrow("open");
});

it("stops at an include that it cannot follow, and when a missing one appears", async () => {
  const base = await fs.readFile(file, "utf8");
  await fs.writeFile(file, `${base}include "*.kdl"\n`);
  await expect(setup.preview(target(), install)).rejects.toThrow("dynamic");
  await fs.writeFile(file, `${base}include "gone.kdl"\n`);
  await expect(setup.preview(target(), install)).rejects.toThrow("include");
  await fs.writeFile(file, `${base}include optional=true "gone.kdl"\n`);
  const preview = await setup.preview(target(), install);
  await fs.writeFile(path.join(directory, "gone.kdl"), "");
  await expect(setup.apply(preview.id, "niri")).rejects.toThrow("changed");
});

it("keeps the saved config when Hyprland cannot load it", async () => {
  const hypr = { desktop: "hyprland" as const, appId, path: path.join(directory, "hyprland.conf") };
  await fs.writeFile(hypr.path, "# mine\n");
  tools.reloadHyprland.mockRejectedValue(new Error("no"));
  const preview = await setup.preview(hypr, install);
  const applied = await setup.apply(preview.id, "hyprland");
  expect(applied.reloadFailed).toBe(true);
  expect(await fs.readFile(hypr.path, "utf8")).toBe(preview.after);
  expect((await fs.stat(applied.backupPath!)).mode & 0o777).toBe(0o600);
});

it("finds the config that holds the user's bindings", async () => {
  const env = { XDG_CONFIG_HOME: directory };
  const place = async (desktop: "niri" | "hyprland", more = {}) => captureConfigPlace(desktop, appId, "/home/me", { ...env, ...more });
  expect((await place("niri")).path).toBe(path.join(directory, "niri/config.kdl"));
  expect((await place("niri", { NIRI_CONFIG: "/else/a.kdl" })).path).toBe("/else/a.kdl");
  expect((await captureConfigPlace("niri", appId, "/home/me", {})).path).toBe("/home/me/.config/niri/config.kdl");
  const hypr = path.join(directory, "hypr");
  await fs.mkdir(hypr);
  expect(await place("hyprland")).toEqual({ path: path.join(hypr, "hyprland.conf"), binding: `bind = CTRL SHIFT, 2, global, ${appId}:capture-window` });
  await fs.writeFile(path.join(hypr, "bindings.conf"), "");
  expect((await place("hyprland")).path).toBe(path.join(hypr, "bindings.conf"));
  await fs.writeFile(path.join(hypr, "hyprland.lua"), "");
  expect(await place("hyprland")).toEqual({ path: path.join(hypr, "hyprland.lua"), binding: `hl.bind("CTRL + SHIFT + 2", hl.dsp.global("${appId}:capture-window"))` });
  await fs.writeFile(path.join(hypr, "bindings.lua"), "");
  expect((await place("hyprland")).path).toBe(path.join(hypr, "bindings.lua"));
});
