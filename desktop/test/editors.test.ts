import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { chooseEditor, editorArgs, type EditorPlaces, findEditors, handleEditorIpc, listEditors, openInEditor } from "../src/main/editors";
import { recordPickedFolder } from "../src/main/folders";

let tmp: string;
let places: EditorPlaces;
let bin: string;

function executable(file: string): string {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, "#!/bin/sh\n", { mode: 0o755 });
  return file;
}

beforeEach(() => {
  tmp = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "editors-")));
  bin = path.join(tmp, "bin");
  places = { dirs: [bin], home: path.join(tmp, "home"), platform: "darwin", applications: path.join(tmp, "Applications") };
});
afterEach(() => fs.rmSync(tmp, { recursive: true, force: true }));

const app = (...parts: string[]) => executable(path.join(tmp, "Applications", ...parts));
const ids = () => listEditors(tmp, places).editors.map(({ id }) => id);

describe("listEditors", () => {
  it("finds a command on the PATH, and an app without one", () => {
    expect(listEditors(tmp, places)).toEqual({ editors: [], chosen: null });
    executable(path.join(bin, "code"));
    app("GoLand.app", "Contents", "MacOS", "goland");
    expect(ids()).toEqual(["vscode", "goland"]);
  });

  it("never takes the `cursor` on the PATH, which can be the agent CLI", () => {
    executable(path.join(bin, "cursor"));
    expect(findEditors(places)).toEqual([]);
    app("Cursor.app", "Contents", "Resources", "app", "bin", "cursor");
    expect(ids()).toEqual(["cursor"]);
  });
});

describe("chooseEditor", () => {
  it("saves an editor of this computer and refuses every other id", () => {
    executable(path.join(bin, "code"));
    executable(path.join(bin, "codium"));
    expect(chooseEditor(tmp, places, "vscodium")).toBe(true);
    for (const id of ["goland", "/bin/sh", "", null, { id: "vscode" }]) expect(chooseEditor(tmp, places, id)).toBe(false);
    expect(listEditors(tmp, places).chosen).toBe("vscodium");
  });

  it("answers only the app's own page", () => {
    executable(path.join(bin, "code"));
    const handlers = new Map<string, (...args: unknown[]) => unknown>();
    const listen = (own: boolean) =>
      handleEditorIpc({
        ipcMain: { handle: (channel, handler) => void handlers.set(channel, handler as (...args: unknown[]) => unknown) },
        fromAppPage: () => own,
        stateDir: tmp,
        dataDir: tmp,
        places: () => places,
        env: () => ({}),
      });
    listen(false);
    expect(handlers.get("editors:choose")!({}, "vscode")).toBe(false);
    expect(fs.existsSync(path.join(tmp, "editor.json"))).toBe(false);
    listen(true);
    expect(handlers.get("editors:choose")!({}, "vscode")).toBe(true);
  });
});

describe("editorArgs", () => {
  it("opens a folder, a file and a line in each style", () => {
    expect(editorArgs("goto", "/p", "/p/a.ts", 7)).toEqual(["--goto", "/p/a.ts:7"]);
    expect(editorArgs("direct-path", "/p", null, null)).toEqual(["/p"]);
    expect(editorArgs("direct-path", "/p", "/p/a.ts", 7)).toEqual(["/p/a.ts:7"]);
    expect(editorArgs("line-column", "/p", "/p/a.ts", 7)).toEqual(expect.arrayContaining(["--line", "7", "/p/a.ts"]));
  });
});

describe("openInEditor", () => {
  const launch = vi.fn(async (_command: string, _args: string[], _env: Record<string, string>) => true);
  const open = (folder: unknown, file: unknown = null, line: unknown = null, editor: unknown = null) =>
    openInEditor({ folder, file, line, editor }, { stateDir: tmp, dataDir: tmp }, places, { PATH: bin }, launch);
  let project: string;

  beforeEach(() => {
    launch.mockClear();
    project = path.join(tmp, "project");
    fs.mkdirSync(project);
    fs.writeFileSync(path.join(project, "a $(x).ts"), "");
    fs.writeFileSync(path.join(tmp, "secret.txt"), "");
    recordPickedFolder(tmp, project);
    executable(path.join(bin, "code"));
    executable(path.join(bin, "codium"));
  });

  it("passes the path as one argument", async () => {
    expect(await open(project, "a $(x).ts", 3)).toBe(true);
    expect(launch).toHaveBeenCalledWith(path.join(bin, "code"), ["--goto", `${project}/a $(x).ts:3`], { PATH: bin });
  });

  it("refuses a folder that the user did not pick, a file outside it and an unknown editor", async () => {
    fs.symlinkSync(path.join(tmp, "secret.txt"), path.join(project, "link.txt"));
    for (const [folder, file, editor] of [
      [tmp, null, null],
      [null, null, null],
      [project, "../secret.txt", null],
      [project, "link.txt", null],
      [project, 5, null],
      [project, null, "/bin/sh"],
    ]) {
      expect(await open(folder, file, null, editor)).toBe(false);
    }
    expect(launch).not.toHaveBeenCalled();
  });

  it("remembers the chosen editor, and falls back when it is gone", async () => {
    expect(listEditors(tmp, places).chosen).toBe("vscode");
    expect(await open(project, null, null, "vscodium")).toBe(true);
    expect(listEditors(tmp, places).chosen).toBe("vscodium");
    await open(project);
    expect(launch.mock.lastCall![0]).toBe(path.join(bin, "codium"));
    fs.rmSync(path.join(bin, "codium"));
    expect(listEditors(tmp, places).chosen).toBe("vscode");
  });
});
