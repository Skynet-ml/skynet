/** The session bus and the desktop of a Linux session, for the capture of a window. */
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { DBusError, Message, type MessageBus, type MessageLike, sessionBus } from "dbus-next";

const CALL_MS = 5_000;
const MAX_PNG = 32 * 1024 * 1024;
const PNG_HEADER = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
const NOT_THERE = ["ServiceUnknown", "NameHasNoOwner", "UnknownObject", "UnknownInterface", "UnknownMethod"];

export type Desktop = "gnome" | "kde" | "hyprland" | "niri";

/** Whether the session runs this desktop. A sandboxed package cannot use what the desktop gives to its own programs. */
export function onDesktop(name: Desktop, env: NodeJS.ProcessEnv = process.env): boolean {
  return !env.FLATPAK_ID && !env.SNAP && (env.XDG_CURRENT_DESKTOP ?? "").toLowerCase().split(":").includes(name);
}

/** The service does not exist here. Any other error is an answer of the desktop, such as a refusal. */
export function notThere(error: unknown): boolean {
  return error instanceof DBusError && NOT_THERE.some((name) => error.type === `org.freedesktop.DBus.Error.${name}`);
}

/** One connection to a bus. Each call has a time limit, and an error of the connection ends it. */
export class BusConnection {
  /** The name that the bus gave to this connection. */
  name = "";
  closed = false;
  private readonly lost: Promise<never>;

  constructor(readonly bus: MessageBus = sessionBus()) {
    this.lost = new Promise((_, reject) => void bus.on("error", reject));
    // The connection can end between two calls.
    void this.lost.catch(() => {});
  }

  async wait<T>(pending: Promise<T>, limit = CALL_MS): Promise<T> {
    let timer: NodeJS.Timeout | undefined;
    const late = new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(new Error("the desktop did not answer in time")), limit);
    });
    try {
      return await Promise.race([pending, this.lost, late]);
    } finally {
      clearTimeout(timer);
    }
  }

  /** Call a method, and give the values of its answer. */
  async call(message: MessageLike, limit?: number): Promise<unknown[]> {
    const reply = await this.wait(this.bus.call(new Message(message)), limit);
    if (!reply) throw new Error("the desktop gave no answer");
    this.name = reply.destination;
    return reply.body as unknown[];
  }

  /** The properties of an interface. Null when the service does not exist. */
  async properties(destination: string, objectPath: string, iface: string): Promise<Record<string, unknown> | null> {
    try {
      const [all] = await this.call({ destination, path: objectPath, interface: "org.freedesktop.DBus.Properties", member: "GetAll", signature: "s", body: [iface] });
      return Object.fromEntries(Object.entries(all as Record<string, { value: unknown }>).map(([key, variant]) => [key, variant.value]));
    } catch (error) {
      if (notThere(error)) return null;
      throw error;
    }
  }

  close(): void {
    if (this.closed) return;
    this.closed = true;
    this.bus.disconnect();
  }
}

/** Read the PNG file that the desktop wrote. The file stays: it can be one that the user keeps. */
export async function readPng(file: string | URL): Promise<Buffer> {
  const name = file instanceof URL || file.startsWith("file:") ? fileURLToPath(file) : file;
  if (!path.isAbsolute(name)) throw new Error("the picture has no usable place");
  const handle = await fs.open(name, "r");
  try {
    const stat = await handle.stat();
    if (!stat.isFile() || stat.size > MAX_PNG) throw new Error("the picture is not a usable file");
    const bytes = Buffer.alloc(stat.size);
    let read = 0;
    while (read < bytes.length) {
      const { bytesRead } = await handle.read(bytes, read, bytes.length - read, read);
      if (!bytesRead) throw new Error("the picture is not complete");
      read += bytesRead;
    }
    if (!bytes.subarray(0, 8).equals(PNG_HEADER)) throw new Error("the picture is not a PNG");
    return bytes;
  } finally {
    await handle.close();
  }
}
