import type { Session } from "electron";

export interface MicrophoneAccess {
  /** What macOS decided for this app. */
  status: () => string;
  /** Show the macOS question; resolves to the user's answer. */
  ask: () => Promise<boolean>;
}

/**
 * True when macOS lets this app record. Without this check Chromium records
 * silence, and dictation reports that nobody spoke.
 */
export async function microphoneAllowed(access: MicrophoneAccess): Promise<boolean> {
  const status = access.status();
  if (status === "not-determined") return access.ask();
  return status === "granted";
}

/** Settle macOS microphone access before a page records. Other permissions keep Electron's default, which allows them. */
export function setupMicrophone(ses: Pick<Session, "setPermissionRequestHandler">, access: MicrophoneAccess, log: (line: string) => void): void {
  ses.setPermissionRequestHandler((_contents, permission, callback, details) => {
    const audio = permission === "media" && "mediaTypes" in details && details.mediaTypes?.includes("audio");
    if (!audio) return callback(true);
    microphoneAllowed(access).then(
      (allowed) => {
        log(`microphone ${allowed ? "allowed" : "refused"} (macOS: ${access.status()})`);
        callback(allowed);
      },
      (err: unknown) => {
        log(`microphone question failed: ${String(err)}`);
        callback(false);
      },
    );
  });
}
