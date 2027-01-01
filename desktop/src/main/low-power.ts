import { execFile } from "node:child_process";
import { readFile } from "node:fs/promises";
import type { Socket } from "node:net";
import { Message, MessageFlag, systemBus, Variant, type MessageBus } from "dbus-next";
import { isLinux, isMac } from "./platform";

/** A window asks each minute and at each change of focus. */
const FRESH_MS = 30_000;
const SCRIPT = 'ObjC.import("Foundation"); Boolean($.NSProcessInfo.processInfo.isLowPowerModeEnabled)';

const askMac = (): Promise<string> =>
  new Promise((resolve, reject) => {
    execFile("/usr/bin/osascript", ["-l", "JavaScript", "-e", SCRIPT], { timeout: 1_500 }, (err, out) => (err ? reject(err) : resolve(out)));
  });

const PROBE_MS = 1_500;
const PROFILE_SERVICES = ["org.freedesktop.UPower.PowerProfiles", "net.hadess.PowerProfiles"];

/** The stream is not in the types. `disconnect` closes only one half of it, so a silent bus would keep it open. */
type PowerBus = MessageBus & { readonly _connection?: { readonly stream?: Socket } };

async function activeProfile(connect: () => MessageBus): Promise<string | null> {
  const bus: PowerBus = connect();
  let timer: NodeJS.Timeout | undefined;
  // A lost bus leaves a call without an answer.
  const lost = new Promise<null>((resolve) => {
    bus.on("error", () => resolve(null));
    bus._connection?.stream?.once("end", () => resolve(null));
    timer = setTimeout(() => resolve(null), PROBE_MS);
  });
  try {
    for (const name of PROFILE_SERVICES) {
      const request = new Message({
        destination: name,
        path: `/${name.replaceAll(".", "/")}`,
        interface: "org.freedesktop.DBus.Properties",
        member: "Get",
        flags: MessageFlag.NO_AUTO_START,
        signature: "ss",
        body: [name, "ActiveProfile"],
      });
      const reply = await Promise.race([bus.call(request).catch(() => undefined), lost]);
      if (reply === null) return null;
      const profile: unknown = reply?.body[0];
      if (profile instanceof Variant && typeof profile.value === "string") return profile.value;
    }
    return null;
  } finally {
    clearTimeout(timer);
    bus.disconnect();
    bus._connection?.stream?.destroy();
  }
}

/** The mode of a Linux computer by the rules of T3 (apps/desktop/src/telemetry/DesktopLowPowerMode.ts). */
export async function askLinux(connect: () => MessageBus = systemBus, acpi: () => Promise<string> = () => readFile("/sys/firmware/acpi/platform_profile", "utf8")): Promise<string> {
  const profile = await activeProfile(connect).catch(() => null);
  if (profile === "power-saver") return "true";
  if (profile === "balanced" || profile === "performance") return "false";
  const firmware = (await acpi().catch(() => "")).trim();
  // "quiet" and "cool" are about heat, not about the battery.
  return firmware === "" ? "" : String(firmware === "low-power");
}

/**
 * Read whether this computer is in Low Power Mode. Electron's powerMonitor
 * knows only the battery, and work on battery is not this mode. Nobody reads
 * it on Windows: T3 does not know it there either.
 *
 * Returns:
 *   Reads the mode, at most once in 30 seconds. Null when it is not known: an error, or Windows.
 */
export function lowPowerReader(platform?: NodeJS.Platform, ask: () => Promise<string> = isLinux(platform) ? askLinux : askMac): () => Promise<boolean | null> {
  let last: { at: number; mode: Promise<boolean | null> } | null = null;
  return () => {
    if (!isMac(platform) && !isLinux(platform)) return Promise.resolve(null);
    if (last === null || Date.now() - last.at >= FRESH_MS) {
      last = {
        at: Date.now(),
        mode: ask().then(
          (text) => ({ true: true, false: false })[text.trim()] ?? null,
          () => null,
        ),
      };
    }
    return last.mode;
  };
}
