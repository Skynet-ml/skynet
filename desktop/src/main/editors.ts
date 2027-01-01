import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import type { IpcMain, IpcMainInvokeEvent } from "electron";
import { findExecutable } from "./cli-detect";
import { resolvePickedFile, resolvePickedFolder } from "./folders";
import type { Platform } from "./platform";

// The editors, their arguments and their app names come from T3 Code
// (packages/contracts/src/editor.ts, packages/shared/src/editor.ts,
// apps/server/src/process/externalLauncher.ts). Copyright (c) 2026 T3 Tools Inc., MIT License.

/** How an editor takes a line: `--goto path:line`, `path:line`, or `--line line path`. */
type LineStyle = "goto" | "direct-path" | "line-column";

interface Editor {
  id: string;
  label: string;
  commands: string[];
  style: LineStyle;
  /** Arguments before all others. */
  baseArgs?: string[];
  /** Arguments that only the command on the PATH needs, not the one in the app. */
  pathArgs?: string[];
  /** Names of the macOS app, when they differ from the label. */
  apps?: string[];
  /** Where the PATH command counts: "last" and "never" are for names that another program also uses. */
  onPath?: "last" | "never";
}

const jetbrains = (id: string, label: string, apps?: string[]): Editor => ({ id, label, commands: [id], style: "line-column", apps });

const EDITORS: readonly Editor[] = [
  // The `cursor` on the PATH can be the Cursor Agent CLI, so only the app counts.
  { id: "cursor", label: "Cursor", commands: ["cursor"], style: "goto", baseArgs: ["--classic"], onPath: "never" },
  { id: "trae", label: "Trae", commands: ["trae"], style: "goto" },
  { id: "kiro", label: "Kiro", commands: ["kiro"], style: "goto", pathArgs: ["ide"] },
  { id: "vscode", label: "VS Code", commands: ["code"], style: "goto", apps: ["Visual Studio Code"] },
  { id: "vscode-insiders", label: "VS Code Insiders", commands: ["code-insiders"], style: "goto", apps: ["Visual Studio Code - Insiders"] },
  { id: "vscodium", label: "VSCodium", commands: ["codium"], style: "goto" },
  // OpenZFS also has a `zed` command.
  { id: "zed", label: "Zed", commands: ["zed", "zeditor"], style: "direct-path", apps: ["Zed", "Zed Preview", "Zed Nightly", "Zed Dev"], onPath: "last" },
  { id: "antigravity", label: "Antigravity", commands: ["antigravity-ide", "agy-ide"], style: "goto", apps: ["Antigravity IDE"] },
  jetbrains("idea", "IntelliJ IDEA", ["IntelliJ IDEA", "IntelliJ IDEA CE", "IntelliJ IDEA Ultimate"]),
  jetbrains("aqua", "Aqua"),
  jetbrains("clion", "CLion"),
  jetbrains("datagrip", "DataGrip"),
  jetbrains("dataspell", "DataSpell"),
  jetbrains("goland", "GoLand"),
  jetbrains("phpstorm", "PhpStorm"),
  jetbrains("pycharm", "PyCharm", ["PyCharm", "PyCharm CE"]),
  jetbrains("rider", "Rider", ["Rider", "JetBrains Rider"]),
  jetbrains("rubymine", "RubyMine"),
  jetbrains("rustrover", "RustRover"),
  jetbrains("webstorm", "WebStorm"),
  { id: "devin", label: "Devin", commands: ["devin-desktop"], style: "goto" },
];

const CHOICE_FILE = "editor.json";

/** Where the editors of this computer are. */
export interface EditorPlaces {
  /** The folders of the login PATH. */
  dirs: string[];
  home: string;
  platform: Platform;
  /** The system's app folder; a test gives its own. */
  applications?: string;
}

interface FoundEditor {
  editor: Editor;
  command: string;
  args: string[];
}

const isExecutable = (file: string): boolean => {
  try {
    fs.accessSync(file, fs.constants.X_OK);
    return fs.statSync(file).isFile();
  } catch {
    return false;
  }
};

const listDir = (dir: string): string[] => {
  try {
    return fs.readdirSync(dir);
  } catch {
    return [];
  }
};

/** The editor's command inside its macOS app: a plain "<name>.app", or a versioned "<name> 2026.1.app". */
function commandInApp(editor: Editor, folders: { dir: string; entries: string[] }[]): string | null {
  for (const { dir, entries } of folders) {
    for (const name of editor.apps ?? [editor.label]) {
      const versions = entries.filter((entry) => entry.startsWith(`${name} `) && /^[\d.]+\.app$/.test(entry.slice(name.length + 1)));
      versions.sort((a, b) => b.localeCompare(a, undefined, { numeric: true }));
      for (const app of [`${name}.app`, ...versions]) {
        const contents = path.join(dir, app, "Contents");
        const files =
          editor.style === "line-column"
            ? editor.commands.map((command) => path.join(contents, "MacOS", command))
            : editor.id === "zed"
              ? [path.join(contents, "MacOS", "cli")]
              : [...editor.commands, "code"].map((command) => path.join(contents, "Resources", "app", "bin", command));
        const found = files.find(isExecutable);
        if (found) return found;
      }
    }
  }
  return null;
}

/** Find the editors of this computer, in the list's order. It starts none of them. */
export function findEditors({ dirs, home, platform, applications = "/Applications" }: EditorPlaces): FoundEditor[] {
  const mac = platform === "darwin";
  const folders = mac ? [path.join(home, "Applications"), applications].map((dir) => ({ dir, entries: listDir(dir) })) : [];
  const toolbox = path.join(home, "Library", "Application Support", "JetBrains", "Toolbox", "scripts");
  const search = (editor: Editor, places: string[]): string | null => {
    for (const command of editor.commands) {
      const found = findExecutable(command, places, platform);
      if (found) return found;
    }
    return null;
  };
  return EDITORS.flatMap((editor) => {
    const own = editor.baseArgs ?? [];
    const onPath = editor.onPath === "never" ? null : search(editor, dirs);
    const inApp = commandInApp(editor, folders);
    if (onPath && !(editor.onPath === "last" && inApp)) return [{ editor, command: onPath, args: [...own, ...(editor.pathArgs ?? [])] }];
    const command = inApp ?? (mac && editor.style === "line-column" ? search(editor, [toolbox]) : null);
    return command ? [{ editor, command, args: own }] : [];
  });
}

/**
 * The arguments that open `target` in an editor.
 *
 * Args:
 *   style: How the editor takes a line.
 *   root: The project folder.
 *   target: The file, or null for the folder itself.
 *   line: The line in the file, from 1, or null.
 */
export function editorArgs(style: LineStyle, root: string, target: string | null, line: number | null): string[] {
  if (target === null) return style === "goto" ? ["--new-window", root] : [root];
  if (line === null) return [target];
  if (style === "line-column") return [root, "--line", String(line), target];
  // These editors read a number after ":" as a line, so a name such as "a:12" cannot carry one more.
  if (/:\d+(?=:|$)/.test(target)) return [target];
  return style === "goto" ? ["--goto", `${target}:${line}`] : [`${target}:${line}`];
}

function readChoice(dataDir: string): string | null {
  try {
    const parsed = JSON.parse(fs.readFileSync(path.join(dataDir, CHOICE_FILE), "utf8")) as { id?: unknown } | null;
    return typeof parsed?.id === "string" ? parsed.id : null;
  } catch {
    return null;
  }
}

export interface EditorList {
  editors: { id: string; label: string }[];
  /** The editor of a plain "Open in editor": the last one the user chose, else the first; null with no editor. */
  chosen: string | null;
}

/** List the editors for the web app, with the user's choice. */
export function listEditors(dataDir: string, places: EditorPlaces): EditorList {
  const editors = findEditors(places).map(({ editor }) => ({ id: editor.id, label: editor.label }));
  const saved = readChoice(dataDir);
  return { editors, chosen: editors.find(({ id }) => id === saved)?.id ?? editors[0]?.id ?? null };
}

/** Save the user's choice and open nothing. False for an editor that is not on this computer. */
export function chooseEditor(dataDir: string, places: EditorPlaces, id: unknown): boolean {
  if (!findEditors(places).some(({ editor }) => editor.id === id)) return false;
  fs.writeFileSync(path.join(dataDir, CHOICE_FILE), JSON.stringify({ id }));
  return true;
}

export interface OpenRequest {
  folder: unknown;
  /** A file in the folder, or null for the folder itself. */
  file: unknown;
  line: unknown;
  /** An editor id, which becomes the user's choice; null opens the choice. */
  editor: unknown;
}

/** Start a program that outlives the app. Resolves false when it cannot start. */
export type Launch = (command: string, args: string[], env: Record<string, string>) => Promise<boolean>;

const launchDetached: Launch = (command, args, env) =>
  new Promise((resolve) => {
    const child = spawn(command, args, { detached: true, stdio: "ignore", env });
    child.once("error", () => resolve(false));
    child.once("spawn", () => {
      child.unref();
      resolve(true);
    });
  });

/**
 * Open a picked folder, or a file inside it, in an editor. The path passes the
 * same checks as "Open in Finder" and the chat's file links, and it goes to the
 * editor as an argument, never through a shell.
 *
 * Returns:
 *   False when the path is refused or no editor starts.
 */
export async function openInEditor(
  { folder, file, line, editor }: OpenRequest,
  dirs: { stateDir: string; dataDir: string },
  places: EditorPlaces,
  env: Record<string, string>,
  launch: Launch = launchDetached,
): Promise<boolean> {
  const root = resolvePickedFolder(dirs.stateDir, folder, places.platform);
  if (root === null) return false;
  const target = file === null || file === undefined ? null : resolvePickedFile(dirs.stateDir, folder, file);
  if (target === null && file !== null && file !== undefined) return false;
  const id = editor ?? listEditors(dirs.dataDir, places).chosen;
  const found = findEditors(places).find((entry) => entry.editor.id === id);
  if (!found) return false;
  const at = Number.isSafeInteger(line) && (line as number) > 0 ? (line as number) : null;
  const opened = await launch(found.command, [...found.args, ...editorArgs(found.editor.style, root, target, at)], env);
  if (opened && editor) fs.writeFileSync(path.join(dirs.dataDir, CHOICE_FILE), JSON.stringify({ id }));
  return opened;
}

export interface EditorIpcOptions {
  ipcMain: Pick<IpcMain, "handle">;
  fromAppPage: (event: IpcMainInvokeEvent) => boolean;
  stateDir: string;
  dataDir: string;
  places: () => EditorPlaces;
  env: () => Record<string, string>;
}

export function handleEditorIpc({ ipcMain, fromAppPage, stateDir, dataDir, places, env }: EditorIpcOptions): void {
  ipcMain.handle("editors:list", (event): EditorList => {
    if (!fromAppPage(event)) return { editors: [], chosen: null };
    return listEditors(dataDir, places());
  });
  ipcMain.handle("editors:choose", (event, id: unknown) => fromAppPage(event) && chooseEditor(dataDir, places(), id));
  ipcMain.handle("editors:open", (event, folder: unknown, file: unknown, line: unknown, editor: unknown) => {
    if (!fromAppPage(event)) return false;
    return openInEditor({ folder, file, line, editor }, { stateDir, dataDir }, places(), env());
  });
}
