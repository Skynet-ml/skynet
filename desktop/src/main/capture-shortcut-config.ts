/**
 * Write the capture binding into the config of niri or Hyprland, as T3 Code does
 * (MIT, CaptureShortcutConfig.ts). The user sees the change first. The app then
 * writes exactly that change, keeps a backup, and stops when the file is different.
 */
import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { constants } from "node:fs";
import fs from "node:fs/promises";
import path from "node:path";
import { promisify } from "node:util";
import { type CaptureConfigFormat, type CaptureConfigOperation, captureConfigBinding, captureConfigKeys, editCaptureConfig, HYPRLAND_ACTION, niriConfigConflict, niriConfigIncludes } from "./capture-config-edit";
import { CaptureConfigError } from "./capture-config-error";

const execute = promisify(execFile);
const MAX_BYTES = 1024 * 1024;
const MAX_FILES = 64;
const MAX_DEPTH = 10;

export type ConfigDesktop = "niri" | "hyprland";
export interface ConfigTarget {
  desktop: ConfigDesktop;
  path: string;
  appId: string;
}
export interface ConfigRequest {
  operation: CaptureConfigOperation;
  shortcut?: string;
}
export interface ConfigPreview {
  id: string;
  path: string;
  /** The file behind a link. */
  resolvedPath: string;
  before: string;
  after: string;
  shortcut: string;
  operation: CaptureConfigOperation;
}
interface HyprlandBinding {
  modmask: number;
  key: string;
  dispatcher: string;
  arg: string;
}
type Snapshot = Awaited<ReturnType<typeof readSnapshot>>;

const configHome = (home: string, env: NodeJS.ProcessEnv) => env.XDG_CONFIG_HOME || path.join(home, ".config");

/** The config file that holds the binding, and the binding to write there by hand. */
export async function captureConfigPlace(desktop: ConfigDesktop, appId: string, home: string, env: NodeJS.ProcessEnv = process.env): Promise<{ path: string; binding: string }> {
  if (desktop === "niri") return { path: env.NIRI_CONFIG || path.join(configHome(home, env), "niri", "config.kdl"), binding: captureConfigBinding("niri", appId) };
  const folder = path.join(configHome(home, env), "hypr");
  const exists = (name: string) => fs.access(path.join(folder, name)).then(() => true, () => false);
  const end = (await exists("hyprland.lua")) ? "lua" : "conf";
  // Omarchy keeps its own defaults apart, and the user's bindings in this file.
  const file = (await exists(`bindings.${end}`)) ? `bindings.${end}` : `hyprland.${end}`;
  return { path: path.join(folder, file), binding: captureConfigBinding(end === "lua" ? "hyprland-lua" : "hyprland", appId) };
}

async function readSnapshot(file: string) {
  const resolvedPath = await fs.realpath(file);
  const handle = await fs.open(resolvedPath, constants.O_RDONLY | constants.O_NONBLOCK | constants.O_NOFOLLOW);
  try {
    const stat = await handle.stat();
    if (!stat.isFile() || stat.size > MAX_BYTES) throw new Error("not a small file");
    const bytes = await handle.readFile();
    if (bytes.length > MAX_BYTES) throw new Error("not a small file");
    const text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
    if (text.includes("\0")) throw new Error("not a text file");
    return { path: file, resolvedPath, text, bytes, stat };
  } finally {
    await handle.close();
  }
}

const limits = { timeout: 5_000, maxBuffer: MAX_BYTES };
const defaultTools = {
  validateNiri: async (file: string): Promise<void> => {
    await execute("niri", ["validate", "--config", file], limits).catch(() => {
      throw new CaptureConfigError("invalid");
    });
  },
  hyprlandBindings: async (): Promise<HyprlandBinding[]> => {
    const bindings: unknown = JSON.parse((await execute("hyprctl", ["-j", "binds"], limits)).stdout);
    // Without all four fields, a key that is in use could look free.
    if (!Array.isArray(bindings) || !bindings.every((one) => typeof one?.modmask === "number" && [one.key, one.dispatcher, one.arg].every((value) => typeof value === "string"))) throw new Error("no list of bindings");
    return bindings as HyprlandBinding[];
  },
  reloadHyprland: async (): Promise<void> => {
    await execute("hyprctl", ["reload"], limits);
    if ((await execute("hyprctl", ["configerrors"], limits)).stdout.trim()) throw new Error("Hyprland reported config errors");
  },
};

/** The page can apply only the change that this process showed last. */
export class CaptureShortcutConfig {
  private pending:
    | {
        preview: ConfigPreview;
        target: ConfigTarget;
        files: Snapshot[];
        missing: string[];
        checkHyprlandKeys: boolean;
      }
    | undefined;
  private applying = false;

  constructor(
    private readonly home: string,
    private readonly tools: typeof defaultTools = defaultTools,
  ) {}

  private async checkHyprlandKeys(appId: string, shortcut: string) {
    const keys = captureConfigKeys(shortcut);
    const bindings = await this.tools.hyprlandBindings().catch(() => {
      throw new CaptureConfigError("check");
    });
    if (
      bindings.some(
        (binding) =>
          binding.modmask === keys.mask &&
          binding.key.toUpperCase() === keys.key &&
          !(binding.dispatcher === "global" && binding.arg === `${appId}:${HYPRLAND_ACTION}`),
      )
    )
      throw new CaptureConfigError("taken", keys.label);
  }

  async preview(target: ConfigTarget, request: ConfigRequest): Promise<ConfigPreview> {
    if (this.applying) throw new CaptureConfigError("busy");
    this.pending = undefined;
    const root = await readSnapshot(target.path).catch(() => {
      throw new CaptureConfigError("open");
    });
    // A file of the system or the defaults of Omarchy is not the user's to change.
    if (root.stat.uid !== process.getuid?.() || /\/omarchy\/default\//.test(root.resolvedPath)) throw new CaptureConfigError("not-yours");
    const format: CaptureConfigFormat = target.desktop === "niri" ? "niri" : target.path.endsWith(".lua") ? "hyprland-lua" : "hyprland";
    if (!target.path.endsWith(format === "niri" ? ".kdl" : format === "hyprland-lua" ? ".lua" : ".conf")) throw new CaptureConfigError("file-kind");
    const edit = editCaptureConfig(root.text, format, target.appId, request.operation, request.shortcut);
    // Lua bindings appear as opaque callbacks, including our own unchanged shortcut.
    const checkHyprlandKeys =
      request.operation === "install" &&
      (format === "hyprland" || (format === "hyprland-lua" && edit.after !== root.text));
    const files = [root];
    const missing: string[] = [];
    if (target.desktop === "niri") {
      const visit = async (file: Snapshot, depth: number) => {
        if (
          depth > MAX_DEPTH ||
          files.length > MAX_FILES ||
          files.reduce((size, item) => size + item.bytes.length, 0) > MAX_BYTES
        )
          throw new CaptureConfigError("too-many");
        for (const include of niriConfigIncludes(file.text)) {
          if (include.path.includes("$") || /[*?[\]]/.test(include.path)) throw new CaptureConfigError("dynamic");
          const place = include.path.startsWith("~/") ? path.join(this.home, include.path.slice(2)) : path.resolve(path.dirname(file.path), include.path);
          let child: Snapshot;
          try {
            child = await readSnapshot(place);
          } catch (error) {
            if (include.optional && (error as NodeJS.ErrnoException).code === "ENOENT") {
              missing.push(place);
              continue;
            }
            throw new CaptureConfigError("include");
          }
          if (files.some((item) => item.resolvedPath === child.resolvedPath)) continue;
          files.push(child);
          if (request.operation === "install" && niriConfigConflict(child.text, target.appId, edit.shortcut)) throw new CaptureConfigError("taken", edit.shortcut, child.path);
          await visit(child, depth + 1);
        }
      };
      await visit(root, 0);
    } else if (checkHyprlandKeys) {
      await this.checkHyprlandKeys(target.appId, edit.shortcut);
    }
    const preview: ConfigPreview = {
      id: randomUUID(),
      path: root.path,
      resolvedPath: root.resolvedPath,
      before: root.text,
      after: edit.after,
      shortcut: edit.shortcut,
      operation: request.operation,
    };
    this.pending = { preview, target, files, missing, checkHyprlandKeys };
    return preview;
  }

  /** Write the change that the user saw. `reloadFailed`: the file is saved, but Hyprland did not take it. */
  async apply(id: unknown, desktop: ConfigDesktop): Promise<{ backupPath: string | null; reloadFailed: boolean }> {
    const pending = this.pending;
    if (this.applying || !pending || pending.preview.id !== id || pending.target.desktop !== desktop) throw new CaptureConfigError("expired");
    this.pending = undefined;
    this.applying = true;
    const { preview, files } = pending;
    const root = files[0]!;
    const directory = path.dirname(root.resolvedPath);
    const temporary = path.join(directory, `.skynet-capture-${randomUUID()}.tmp`);
    let staged = false;
    try {
      const unchanged = async () => {
        for (const place of pending.missing) {
          const there = await fs.lstat(place).then(() => true, (error: NodeJS.ErrnoException) => error.code !== "ENOENT");
          if (there) throw new CaptureConfigError("changed");
        }
        for (const original of files) {
          const current = await readSnapshot(original.path).catch(() => undefined);
          if (
            !current ||
            current.resolvedPath !== original.resolvedPath ||
            current.stat.ino !== original.stat.ino ||
            current.stat.mode !== original.stat.mode ||
            !current.bytes.equals(original.bytes)
          )
            throw new CaptureConfigError("changed");
        }
      };
      await unchanged();
      if (pending.checkHyprlandKeys) await this.checkHyprlandKeys(pending.target.appId, preview.shortcut);
      if (preview.before === preview.after) return { backupPath: null, reloadFailed: false };
      await fs.writeFile(temporary, preview.after, { flag: "wx", mode: root.stat.mode & 0o777 });
      staged = true;
      await fs.chmod(temporary, root.stat.mode & 0o777);
      if (desktop === "niri") {
        // niri looks for included files beside the chosen path, not beside the file behind a link.
        const validationPath = path.join(path.dirname(root.path), path.basename(temporary));
        // A linked folder reaches the same file under another name.
        if ((await fs.realpath(path.dirname(root.path))) === directory) {
          await this.tools.validateNiri(validationPath);
        } else {
          await fs.symlink(temporary, validationPath);
          try {
            await this.tools.validateNiri(validationPath);
          } finally {
            await fs.unlink(validationPath);
          }
        }
      }
      await unchanged();
      const backupPath = `${root.resolvedPath}.skynet-capture-backup-${randomUUID()}`;
      await fs.writeFile(backupPath, root.bytes, { flag: "wx", mode: 0o600 });
      await fs.rename(temporary, root.resolvedPath);
      staged = false;
      const reloadFailed = desktop === "hyprland" && (await this.tools.reloadHyprland().then(() => false, () => true));
      return { backupPath, reloadFailed };
    } finally {
      if (staged) await fs.unlink(temporary).catch(() => undefined);
      this.applying = false;
    }
  }
}
