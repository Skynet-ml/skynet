import { describe, expect, it } from "vitest";
import { captureConfigBinding, captureConfigKeys, editCaptureConfig, niriConfigConflict, niriConfigIncludes } from "../src/main/capture-config-edit";
import { readKdlNodes } from "../src/main/capture-config-kdl";

const app = "com.skynet.desktop";
const binding = captureConfigBinding("niri", app, "Ctrl+Shift+2");

describe("niri capture config edits", () => {
  it("inserts into the existing top-level binds, preserving unrelated text", () => {
    const before =
      '// My desktop\ninput { keyboard { xkb { layout "us"; }; }; }\nbinds {\n    Mod+Q { spawn "kitty"; } // keep me\n}\n';
    const result = editCaptureConfig(before, "niri", app, "install");
    expect(result.after).toBe(before.replace("\n}\n", `\n    ${binding}\n}\n`));
    expect(readKdlNodes(result.after).filter((node) => node.name === "binds")).toHaveLength(1);
  });
  it("ignores commented, nested, and string-valued binds and braces", () => {
    const before = `// binds { fake\n/* binds { /* nested */ } */\n/- binds { Ctrl+Shift+2 { quit; } }\nrecent-windows { binds { Alt+Tab { next-window; } }; }\nspawn-at-startup "echo" r#"binds { }"#\n"binds" {\n    Mod+Q { spawn "a } \\" b"; }\n}\n`;
    const valid = before.replace('"a } \\" b"', '"a } b"');
    const result = editCaptureConfig(valid, "niri", app, "install");
    expect(result.after).toContain(`    ${binding}\n}\n`);
    expect(result.after.startsWith(valid.slice(0, valid.indexOf('"binds" {')))).toBe(true);
  });
  it.each(["binds {}", "input { }\n"])("handles compact or absent binds: %s", (before) => {
    const result = editCaptureConfig(before, "niri", app, "install");
    const block = readKdlNodes(result.after).find((node) => node.name === "binds")!;
    expect(block.children.some((node) => node.name === "Ctrl+Shift+2")).toBe(true);
  });
  it("does not duplicate an existing binding, including a custom chord", () => {
    const before = `binds {\n    ${binding.replace("Ctrl+Shift+2", "Alt+Ctrl+Y")}\n}\n`;
    const result = editCaptureConfig(before, "niri", app, "install");
    expect(result.after).toBe(before);
    expect(result.shortcut).toBe("Ctrl+Alt+Y");
  });
  it("replaces and removes only this app's capture binding", () => {
    const other = captureConfigBinding("niri", "com.skynet.other", "Ctrl+Alt+4");
    const before = `binds {\n    ${binding}\n    ${other}\n}\n`;
    const result = editCaptureConfig(before, "niri", app, "install", "Ctrl+Alt+Y");
    expect(result.after).toContain(other);
    expect(result.after).not.toContain("Ctrl+Shift+2");
    expect(result.after).toContain("Ctrl+Alt+Y");
    const removed = editCaptureConfig(result.after, "niri", app, "remove");
    expect(removed.after).toBe(`binds {\n    ${other}\n}\n`);
  });
  it("removes a binding with keys that the user chose by hand", () => {
    for (const keys of ["Mod+Shift+S", "Print"]) {
      const before = `binds {\n    ${binding.replace("Ctrl+Shift+2", keys)}\n}\n`;
      expect(editCaptureConfig(before, "niri", app, "remove")).toEqual({ after: "binds {\n}\n", shortcut: keys });
      expect(() => editCaptureConfig(before, "niri", app, "install")).toThrow("keys");
    }
  });
  it("refuses occupied keys regardless of modifier order, without removing them", () => {
    const before = "binds { Shift+Control+2 { quit; } }";
    expect(niriConfigConflict(before, app, "Ctrl+Shift+2")).toBe(true);
    expect(() => editCaptureConfig(before, "niri", app, "install")).toThrow("taken");
  });
  it.each(["binds {"])("fails safely for malformed structure: %s", (source) => {
    expect(() => editCaptureConfig(source, "niri", app, "install")).toThrow();
  });
});

describe("Hyprland capture config edits", () => {
  it.each(["hyprland", "hyprland-lua"] as const)(
    "is idempotent and reversible for %s",
    (format) => {
      const before =
        format === "hyprland"
          ? "# Keep my preferences\n$mainMod = SUPER\n"
          : "-- Keep my preferences\nhl.config({ general = { border_size = 2 } })\n";
      const added = editCaptureConfig(before, format, app, "install");
      expect(added.after.startsWith(before)).toBe(true);
      expect(editCaptureConfig(added.after, format, app, "install").after).toBe(added.after);
      const changed = editCaptureConfig(added.after, format, app, "install", "Ctrl+Alt+Y");
      expect(changed.after).not.toContain(captureConfigBinding(format, app, "Ctrl+Shift+2"));
      expect(changed.after).toContain(captureConfigBinding(format, app, "Ctrl+Alt+Y"));
      expect(editCaptureConfig(changed.after, format, app, "remove").after.trim()).toBe(
        before.trim(),
      );
    },
  );
  it.each([
    ["hyprland", "bind = SHIFT CTRL, 2, exec, kitty\n"],
    ["hyprland-lua", 'hl.bind("SHIFT + CTRL + 2", hl.dsp.exec_cmd("kitty"))\n'],
  ] as const)("does not steal an existing %s shortcut", (format, source) => {
    expect(() => editCaptureConfig(source, format, app, "install")).toThrow("taken");
  });
  it("recognizes a described binding as this app's capture binding", () => {
    const source = `bindd = CTRL SHIFT, 2, Capture window, global, ${app}:capture-window\n`;
    expect(editCaptureConfig(source, "hyprland", app, "install").after).toBe(source);
    expect(editCaptureConfig(source, "hyprland", app, "remove").after).toBe("");
  });
  it("adds no binding inside a submap that stays open at the end", () => {
    const open = "submap = resize\nbinde = , right, resizeactive, 10 0\n";
    expect(() => editCaptureConfig(open, "hyprland", app, "install")).toThrow("submap");
    for (const end of ["submap = reset\n", "  submap=reset # back\n", "# submap = other\nsubmap = reset\n"])
      expect(editCaptureConfig(open + end, "hyprland", app, "install").after).toContain(captureConfigBinding("hyprland", app));
    const installed = `${captureConfigBinding("hyprland", app)}\n${open}`;
    expect(editCaptureConfig(installed, "hyprland", app, "install").after).toBe(installed);
    expect(editCaptureConfig(installed, "hyprland", app, "remove").after).toBe(open);
  });
  it.each(["return {}"])("does not guess how to edit complex Lua", (source) => {
    expect(() => editCaptureConfig(source, "hyprland-lua", app, "install")).toThrow("lua");
  });
  it.each(['Ctrl+"\nexec'])("rejects unsafe or ambiguous keys: %s", (keys) => {
    expect(() => editCaptureConfig("", "hyprland", app, "install", keys)).toThrow();
  });
});

it("reads the keys in any order, with their bits in Hyprland", () => {
  expect(captureConfigKeys("super+shift+Control+alt+f12")).toEqual({ label: "Ctrl+Alt+Shift+Super+F12", modifiers: "CTRL ALT SHIFT SUPER", key: "F12", mask: 77 });
  for (const keys of ["Shift+2", "Ctrl", "Ctrl+A+B", "Ctrl+F25", "Ctrl+Space", ""]) expect(() => captureConfigKeys(keys), keys).toThrow("keys");
});

it("finds the included files of a niri config", () => {
  expect(niriConfigIncludes('include "a.kdl"\ninclude optional=true "b.kdl"\n// include "c.kdl"\n')).toEqual([{ path: "a.kdl", optional: false }, { path: "b.kdl", optional: true }]);
});

it("keeps Windows line ends and a comment in front of the end of a binding", () => {
  expect(editCaptureConfig("binds {\r\n}\r\n", "niri", app, "install").after).toBe(`binds {\r\n    ${binding}\r\n}\r\n`);
  const before = `binds {\n    ${binding} /* mine */;\n}\n`;
  expect(editCaptureConfig(before, "niri", app, "remove").after).toContain("/* mine */");
});
