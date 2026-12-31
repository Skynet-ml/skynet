/** The microphones of this device and the order in which the user prefers them for dictation. */

import { readDevicePrefs, setDevicePrefs, type DevicePrefs } from "./device-prefs";

/** Chrome lists the system's choice twice, under these ids. The "System" option stands for both. */
const ALIASES = new Set(["default", "communications"]);
/** The entry of the system's microphone in an order. */
export const SYSTEM_MICROPHONE = "";
/** The longest order that the choices of a device can keep. */
const ORDER_MAX = 500;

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
 * Give the order of preference, with the system's microphone exactly once.
 *
 * Args:
 *   prefs: The saved choices. Without an order, the one chosen microphone comes first.
 *   connected: The labels of now. A new one goes directly below the system's.
 */
export function microphoneOrder(
  { microphone, microphoneOrder: saved }: Pick<DevicePrefs, "microphone" | "microphoneOrder">,
  connected: string[],
): string[] {
  const order = [...new Set([...(saved ? saved.split("\n") : [microphone]), SYSTEM_MICROPHONE])];
  const fresh = [...new Set(connected)].filter((label) => !order.includes(label));
  return order.toSpliced(order.indexOf(SYSTEM_MICROPHONE) + 1, 0, ...fresh);
}

/** Save an order. The last names leave when the text is too long to keep. */
export function saveMicrophoneOrder(order: string[]): void {
  const kept = [...order];
  while (kept.join("\n").length > ORDER_MAX) {
    kept.splice(kept.findLastIndex((label) => label !== SYSTEM_MICROPHONE), 1);
  }
  setDevicePrefs({ microphone: kept[0] ?? SYSTEM_MICROPHONE, microphoneOrder: kept.join("\n") });
}

/**
 * Give the audio constraint for a recording: the first connected microphone of the order.
 * The system's is always connected, so dictation always works.
 */
export async function chosenMicrophone(): Promise<true | MediaTrackConstraints> {
  const devices = await listMicrophones();
  for (const label of microphoneOrder(readDevicePrefs(), [])) {
    if (label === SYSTEM_MICROPHONE) return true;
    const device = devices.find((d) => d.label === label);
    if (device) return { deviceId: { ideal: device.deviceId } };
  }
  return true;
}
