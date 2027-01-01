import fs from "node:fs";
import path from "node:path";
import { runCommand } from "./supervisor";

/**
 * Apple `container` runs each Linux container in its own lightweight VM. It
 * needs macOS 26 or later on Apple silicon; Apple supports no older macOS. The app bundles the CLI and its
 * plugins (scripts/bundle-resources.mjs), so the user installs nothing and
 * needs no admin password.
 */
const MIN_MACOS_MAJOR = 26;

/** The backend's sandbox labels (backend/core/sandbox/providers/apple_container.py). */
const JOB_LABEL = "skynet.job";
const SANDBOX_LABEL = "skynet";
const SANDBOX_LABEL_VALUE = "sandbox";
const APP_LABEL = "skynet.app";

export interface RuntimeCtx {
  bin: string;
  env: Record<string, string>;
  /** Writes a line to the desktop log. */
  log?: (line: string) => void;
  /** The name of a second development copy. The container system is shared, so each copy removes only its own VMs. */
  appName?: string;
}

export interface RuntimeStatus {
  /** macOS version, e.g. "26.1.0". */
  macos: string;
  macosOk: boolean;
  /** The bundled `container` CLI, or null when the bundle has none. */
  path: string | null;
  running: boolean;
  error: string | null;
}

/** The bundled CLI. The install root is two levels up, so the plugins in ../libexec are found. */
export function bundledContainerBin(resourcesDir: string): string {
  return path.join(resourcesDir, "container", "bin", "container");
}

export function macosMajor(version: string): number {
  const major = Number.parseInt(version.split(".")[0] ?? "", 10);
  return Number.isFinite(major) ? major : 0;
}

function isExecutable(file: string): boolean {
  try {
    fs.accessSync(file, fs.constants.X_OK);
    return fs.statSync(file).isFile();
  } catch {
    return false;
  }
}

export function lastLine(text: string): string {
  return text.trim().split("\n").filter(Boolean).pop() ?? "unknown error";
}

async function systemRunning(ctx: RuntimeCtx): Promise<{ running: boolean; error: string | null; installRoot: string | null }> {
  const res = await runCommand(ctx.bin, ["system", "status"], { env: ctx.env, timeoutMs: 30_000 });
  if (res.code !== 0) return { running: false, error: lastLine(res.stderr || res.stdout), installRoot: null };
  const root = /^paths\.installRoot\s+(\S.*?)\s*$/m.exec(res.stdout)?.[1] ?? null;
  return { running: true, error: null, installRoot: root };
}

/**
 * Check macOS, then the bundled CLI, then start the container system when it
 * does not run. `system start` registers a launchd agent for the current user,
 * so it needs no admin password. On the first start it downloads the Linux
 * kernel and the init image, so the first start needs the network.
 */
export async function ensureRuntime(bin: string, macos: string, env: Record<string, string>, log?: fs.WriteStream): Promise<RuntimeStatus> {
  const base = { macos, macosOk: macosMajor(macos) >= MIN_MACOS_MAJOR };
  if (!base.macosOk) return { ...base, path: null, running: false, error: null };
  if (!isExecutable(bin)) return { ...base, path: null, running: false, error: null };
  const ctx = { bin, env };
  let before = await systemRunning(ctx);
  // A system that an old or dev build started keeps its install folder. When that folder is gone, launchd cannot start the network plugin, so each helper VM fails. Restart it from this bundle.
  if (before.running && before.installRoot && !fs.existsSync(before.installRoot)) {
    await runCommand(bin, ["system", "stop"], { env, timeoutMs: 120_000, log });
    before = await systemRunning(ctx);
  }
  if (before.running) return { ...base, path: bin, running: true, error: null };
  const start = await runCommand(bin, ["system", "start", "--enable-kernel-install"], { env, timeoutMs: 20 * 60_000, log });
  if (start.code !== 0) return { ...base, path: bin, running: false, error: lastLine(start.stderr || start.stdout) };
  const after = await systemRunning(ctx);
  return { ...base, path: bin, running: after.running, error: after.error };
}

/**
 * The manifest digest (`sha256:...`) of the linux/arm64 variant of a loaded
 * image, or null when it is not loaded. `image load` wraps the manifest in a
 * new index, so `configuration.descriptor.digest` never equals the digest that
 * the build records (SKY-1133). The variant digest does.
 */
export async function imageDigest(ctx: RuntimeCtx, reference: string): Promise<string | null> {
  const res = await runCommand(ctx.bin, ["image", "inspect", reference], { env: ctx.env, timeoutMs: 60_000 });
  if (res.code !== 0) return null;
  try {
    const images = JSON.parse(res.stdout) as { variants?: { digest?: unknown; platform?: { os?: unknown; architecture?: unknown } }[] }[];
    const variant = images[0]?.variants?.find((v) => v?.platform?.os === "linux" && v.platform.architecture === "arm64");
    const digest = variant?.digest;
    return typeof digest === "string" && /^sha256:[0-9a-f]{64}$/.test(digest) ? digest : null;
  } catch {
    return null;
  }
}

export async function loadImage(ctx: RuntimeCtx, tarFile: string, log?: fs.WriteStream): Promise<void> {
  const res = await runCommand(ctx.bin, ["image", "load", "-i", tarFile], { env: ctx.env, timeoutMs: 60 * 60_000, log });
  if (res.code !== 0) throw new Error(`container image load failed: ${lastLine(res.stderr || res.stdout)}`);
}

/** Every image reference, short form (`name:tag`, no `docker.io/library/`). */
export async function listImages(ctx: RuntimeCtx): Promise<string[]> {
  const res = await runCommand(ctx.bin, ["image", "list", "--quiet"], { env: ctx.env, timeoutMs: 60_000 });
  return res.code === 0 ? res.stdout.split("\n").map((l) => l.trim()).filter(Boolean) : [];
}

export async function deleteImages(ctx: RuntimeCtx, references: string[]): Promise<void> {
  if (references.length) await runCommand(ctx.bin, ["image", "delete", ...references], { env: ctx.env, timeoutMs: 120_000 });
}

/**
 * Check whether a volume exists.
 *
 * Args:
 *   ctx: The container CLI and its environment.
 *   name: The volume name.
 *
 * Returns:
 *   True when the volume exists. False only on the CLI's explicit
 *   "volume not found" answer.
 *
 * Raises:
 *   Error: On any other CLI failure, because a caller that read it as "no
 *   volume" could replace a database that holds the user's data.
 */
export async function volumeExists(ctx: RuntimeCtx, name: string): Promise<boolean> {
  const res = await runCommand(ctx.bin, ["volume", "inspect", name], { env: ctx.env, timeoutMs: 30_000 });
  if (res.code === 0) return true;
  if (/volume not found/i.test(`${res.stderr}\n${res.stdout}`)) return false;
  throw new Error(`container volume inspect ${name} failed: ${lastLine(res.stderr || res.stdout)}`);
}

/** Delete a volume. Throws when the CLI fails, because a volume left behind can hold half-copied data. */
export async function deleteVolume(ctx: RuntimeCtx, name: string): Promise<void> {
  const res = await runCommand(ctx.bin, ["volume", "delete", name], { env: ctx.env, timeoutMs: 60_000 });
  if (res.code !== 0) throw new Error(`container volume delete ${name} failed: ${lastLine(res.stderr || res.stdout)}`);
}

export async function stopContainer(ctx: RuntimeCtx, name: string): Promise<void> {
  await runCommand(ctx.bin, ["stop", name], { env: ctx.env, timeoutMs: 60_000 });
}

async function deleteContainers(ctx: RuntimeCtx, ids: string[]): Promise<void> {
  if (ids.length) await runCommand(ctx.bin, ["delete", "--force", ...ids], { env: ctx.env, timeoutMs: 120_000 });
}

interface ListedContainer {
  id?: unknown;
  configuration?: { id?: unknown; labels?: unknown };
}

/** True for a VM that the backend of this copy started for a job. The normal app gives its VMs no app label. */
export function isSandbox(labels: Record<string, unknown>, appName?: string): boolean {
  return (JOB_LABEL in labels || labels[SANDBOX_LABEL] === SANDBOX_LABEL_VALUE) && labels[APP_LABEL] === appName;
}

/**
 * The ids of every job VM of this copy, running or stopped. The CLI has no label filter,
 * so the list is filtered here.
 */
export async function listSandboxes(ctx: RuntimeCtx): Promise<string[]> {
  const res = await runCommand(ctx.bin, ["list", "--all", "--format", "json"], { env: ctx.env, timeoutMs: 30_000 });
  if (res.code !== 0) return [];
  let items: ListedContainer[];
  try {
    items = JSON.parse(res.stdout) as ListedContainer[];
  } catch {
    return [];
  }
  if (!Array.isArray(items)) return [];
  const ids: string[] = [];
  for (const item of items) {
    const labels = item?.configuration?.labels;
    const id = item?.configuration?.id ?? item?.id;
    if (typeof id === "string" && labels && typeof labels === "object" && isSandbox(labels as Record<string, unknown>, ctx.appName)) ids.push(id);
  }
  return ids;
}

/** Stop and delete every job VM of this copy. */
export async function removeSandboxes(ctx: RuntimeCtx): Promise<void> {
  await deleteContainers(ctx, await listSandboxes(ctx));
}
