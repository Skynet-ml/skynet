import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { CAPTURE_HELPERS } from "../scripts/engine-bundle.mjs";
import { captureWithHelper, changeHelper, type HelperKind, helperState } from "../src/main/capture-linux-helper";
import { captureSetup } from "../src/main/capture-linux-setup";

const PNG = "89504e470d0a1a0a00";
const WINDOW = { title: "Plan", appName: "Editor", processId: 42, bounds: { x: 10, y: 20, width: 800, height: 400 } };

let root: string;
let paths: { resources: string; dataHome: string };
const log = () => fs.readFileSync(path.join(root, "log"), "utf8").trim().split("\n").filter(Boolean);
const bundled = (kind: HelperKind) => path.join(paths.resources, "engine", CAPTURE_HELPERS[`${kind}-snap-shot`]!);
const installed = (kind: HelperKind) => path.join(paths.dataHome, "skynet", `${kind}-capture`, `t3-${kind}-snap-shot`);
const entry = () => path.join(paths.dataHome, "applications", "skynet-kde-capture.desktop");

function script(file: string, body: string) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, `#!${process.execPath}\nconst fs = require("fs"), args = process.argv.slice(2);\nfs.appendFileSync(${JSON.stringify(path.join(root, "log"))}, args.join(" ") + "\\n");\n${body}`, { mode: 0o755 });
}

/** A helper that speaks the protocol of T3 Code's helpers. */
function helper(kind: HelperKind, { check = '{"feedbackAvailable":true}', animate = true } = {}) {
  script(bundled(kind), `
if (args[0] === "check") console.log(${JSON.stringify(check)});
if (args[0] === "capture") { fs.writeFileSync(args[1] + "/capture.png", Buffer.from("${PNG}", "hex")); console.log(${JSON.stringify(JSON.stringify({ window: WINDOW }))}); }
if (args[0] === "feedback") {
  console.log(JSON.stringify({ event: "ready", animate: ${animate} }));
  require("readline").createInterface({ input: process.stdin }).on("line", (line) => {
    fs.appendFileSync(${JSON.stringify(path.join(root, "log"))}, "said " + line + "\\n");
    const { command } = JSON.parse(line);
    if (command === "animate") console.log('{"event":"landed"}');
    if (command === "close") process.exit(0);
  });
}`);
}

beforeEach(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), "sk-helper-"));
  fs.writeFileSync(path.join(root, "log"), "");
  paths = { resources: path.join(root, "app"), dataHome: path.join(root, "da ta$") };
  script(path.join(root, "bin", "kbuildsycoca6"), "");
  script(path.join(root, "bin", "systemd-run"), "");
  vi.stubEnv("PATH", path.join(root, "bin"));
});
afterEach(() => {
  vi.unstubAllEnvs();
  fs.rmSync(root, { recursive: true, force: true });
});

it("installs the helper of KDE for this user, sees an old one, and removes it", async () => {
  expect((await helperState("kde", paths)).status).toBe("missing");
  expect(await captureWithHelper("kde", paths, { flash: true, animate: true })).toBeNull();
  helper("kde");
  expect((await helperState("kde", paths)).status).toBe("not-installed");
  await changeHelper("kde", paths, "install");
  expect(await helperState("kde", paths)).toEqual({ status: "ready", effects: true });
  const text = fs.readFileSync(entry(), "utf8");
  expect(text).toContain("X-KDE-DBUS-Restricted-Interfaces=org.kde.KWin.ScreenShot2");
  // Two rules of the .desktop format apply to a "$": that of the argument and that of the value.
  expect(text).toContain(`Exec="${root}/da ta\\\\$/skynet/kde-capture/t3-kde-snap-shot" check`);
  expect(log()).toContain("--noincremental");
  fs.appendFileSync(bundled("kde"), "// new\n");
  expect((await helperState("kde", paths)).status).toBe("update-required");
  await changeHelper("kde", paths, "remove");
  expect(fs.existsSync(entry()) || fs.existsSync(installed("kde"))).toBe(false);
});

it.each(["kde", "hyprland"] as const)("installs the helper of %s again when it does not start", async (kind) => {
  helper(kind);
  await changeHelper(kind, paths, "install");
  fs.chmodSync(installed(kind), 0o644);
  expect((await helperState(kind, paths)).status).toBe("error");
  vi.stubEnv("XDG_CURRENT_DESKTOP", "Hyprland");
  if (kind === "hyprland") expect(await captureSetup("skynet", paths, "install")).toEqual({ kind, status: "ready" });
  else await changeHelper(kind, paths, "install");
  expect((await helperState(kind, paths)).status).toBe("ready");
  const other = path.join(root, "other");
  fs.writeFileSync(other, "other");
  fs.rmSync(installed(kind));
  fs.symlinkSync(other, installed(kind));
  expect((await helperState(kind, paths)).status).toBe("error");
  await expect(changeHelper(kind, paths, "install")).rejects.toThrow("not a plain file");
  expect(fs.readFileSync(other, "utf8")).toBe("other");
});

it("keeps away from files that are not its own", async () => {
  helper("kde");
  fs.mkdirSync(path.dirname(entry()), { recursive: true });
  fs.writeFileSync(entry(), "[Desktop Entry]\nName=Other\n");
  await expect(changeHelper("kde", paths, "install")).rejects.toThrow("another program");
  fs.rmSync(entry());
  const other = path.join(root, "other");
  fs.writeFileSync(other, "other");
  fs.mkdirSync(path.dirname(installed("kde")), { recursive: true });
  fs.symlinkSync(other, installed("kde"));
  await expect(changeHelper("kde", paths, "install")).rejects.toThrow("not a plain file");
  expect(fs.readFileSync(other, "utf8")).toBe("other");
});

it("says that KDE refuses the helper, without the text of the helper", async () => {
  script(bundled("kde"), 'console.error("T3 Code: org.kde.KWin.ScreenShot2.Error.NoAuthorized"); process.exit(1);');
  await changeHelper("kde", paths, "install");
  expect((await helperState("kde", paths)).status).toBe("no-access");
});

it("takes a picture, and flies it to its place in the window of the app", async () => {
  helper("hyprland");
  await expect(captureWithHelper("hyprland", paths, { flash: true, animate: true })).rejects.toThrow();
  await changeHelper("hyprland", paths, "install");
  const shot = (await captureWithHelper("hyprland", paths, { flash: true, animate: true }))!;
  expect(shot.png.toString("hex")).toBe(PNG);
  expect(shot.window).toMatchObject({ pid: 42, app: "Editor", placeKnown: true });
  expect(shot.feedback?.animationStarted).toBe(true);
  const folder = log().find((line) => line.startsWith("capture "))!.slice(8);
  await shot.feedback!.activate("Skynet");
  await shot.feedback!.animateTo({ x: 0.1, y: 0.2, width: 0.3, height: 0.4 });
  await shot.feedback!.complete();
  expect(log()).toContain(`activate ${process.pid} Skynet`);
  expect(log()).toContain('said {"command":"animate","title":"Skynet","frame":{"x":0.1,"y":0.2,"width":0.3,"height":0.4}}');
  await vi.waitFor(() => expect(fs.existsSync(folder)).toBe(false));
});

it("updates the helper of Hyprland by itself, and works without the effects", async () => {
  helper("hyprland");
  await changeHelper("hyprland", paths, "install");
  helper("hyprland", { check: "{}" });
  const shot = (await captureWithHelper("hyprland", paths, { flash: true, animate: true }))!;
  expect(shot.feedback?.animationStarted).toBe(false);
  expect(log().some((line) => line.startsWith("feedback"))).toBe(false);
  expect(fs.readFileSync(installed("hyprland"))).toEqual(fs.readFileSync(bundled("hyprland")));
  await shot.feedback!.complete();
});
