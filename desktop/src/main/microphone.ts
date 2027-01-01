import type { Session } from "electron";

/** The access of this app to one device: the microphone or the camera. */
export interface MicrophoneAccess {
  /** What macOS decided for this app. */
  status: () => string;
  /** Show the macOS question; resolves to the user's answer. */
  ask: () => Promise<boolean>;
}

/**
 * True when macOS lets this app use the device. Without this check Chromium records
 * silence, and dictation reports that nobody spoke.
 */
export async function microphoneAllowed(access: MicrophoneAccess): Promise<boolean> {
  const status = access.status();
  if (status === "not-determined") return access.ask();
  return status === "granted";
}

/**
 * Answer the permission questions of the app's pages. This is the only permission handler of the session: a second one replaces it.
 * No page opens a program of the computer: links go out through `shell.openExternal` only, as in T3 (DesktopWindow.ts:983).
 * On a Mac, the microphone and the camera wait for the answer of macOS. All else keeps Electron's default, which allows it.
 */
export function setupPermissions(
  ses: Pick<Session, "setPermissionRequestHandler">,
  platform: NodeJS.Platform,
  access: { microphone: MicrophoneAccess; camera: MicrophoneAccess },
  log: (line: string) => void,
): void {
  ses.setPermissionRequestHandler((_contents, permission, callback, details) => {
    if (permission === "openExternal") return callback(false);
    if (platform !== "darwin") return callback(true);
    const types = (permission === "media" && "mediaTypes" in details && details.mediaTypes) || [];
    const devices = [...(types.includes("audio") ? (["microphone"] as const) : []), ...(types.includes("video") ? (["camera"] as const) : [])];
    if (devices.length === 0) return callback(true);
    const settle = async () => {
      for (const device of devices) {
        const allowed = await microphoneAllowed(access[device]);
        log(`${device} ${allowed ? "allowed" : "refused"} (macOS: ${access[device].status()})`);
        if (!allowed) return false;
      }
      return true;
    };
    settle().then(callback, (err: unknown) => {
      log(`${devices.join(" and ")} question failed: ${String(err)}`);
      callback(false);
    });
  });
}
