/** The microphones of this device and the one that the user chose for dictation. */

import { readDevicePrefs } from "./device-prefs";

/** Chrome lists the system's choice twice, under these ids. The "System" option stands for both. */
const ALIASES = new Set(["default", "communications"]);

/**
 * List the microphones by name. A browser hides the names until the user allows the microphone.
 *
 * Returns:
 *   The devices that have a name, without the system aliases.
 */
export async function listMicrophones(): Promise<MediaDeviceInfo[]> {
  const devices = (await navigator.mediaDevices?.enumerateDevices().catch(() => [])) ?? [];
  return devices.filter((d) => d.kind === "audioinput" && d.label && !ALIASES.has(d.deviceId));
}

/**
 * Give the audio constraint for a recording. A microphone that is unplugged falls back to the
 * system's, so dictation always works.
 */
export async function chosenMicrophone(): Promise<true | MediaTrackConstraints> {
  const label = readDevicePrefs().microphone;
  if (!label) return true;
  const device = (await listMicrophones()).find((d) => d.label === label);
  return device ? { deviceId: { ideal: device.deviceId } } : true;
}
