/**
 * Offline dictation in the desktop app's local mode. The app's own backend turns the
 * speech into text on this computer. The model of a language downloads once, before
 * the first take; nothing else uses the network.
 */
import {
  ApiError,
  downloadLocalDictationModel,
  getLocalDictation,
  type LocalDictation,
} from "@/shared/lib/api";
import { readDevicePrefs } from "@/shared/lib/device-prefs";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveLocale } from "@/shared/lib/runtime-locale";

const POLL_MS = 500;

export interface ModelProgress {
  done: number;
  total: number;
}

/** What the check found: go on, the model is new on this computer, or why no take can start. */
export type LocalReady = "ready" | "downloaded" | "stopped" | { error: string };

/** The language code that the offline models use for a locale. */
function modelLanguage(locale: string): string {
  const base = locale.toLowerCase().split("-")[0] ?? "";
  return base === "iw" ? "he" : base;
}

/** The language of an offline take: the choice in Settings, else the app's language. */
export function offlineLanguage(locale: string | undefined): string {
  return readDevicePrefs().dictationLanguage || modelLanguage(locale ?? "en");
}

/** A language's name for the user, in the app's language. */
export function languageName(language: string): string {
  return new Intl.DisplayNames(getActiveLocale(), { type: "language" }).of(language) ?? language;
}

/**
 * Make sure that the model of a language is on this computer, and download it if not.
 *
 * Args:
 *   language: The language of the take.
 *   onProgress: Gets the received and the total bytes during a download.
 *   stopped: True when the user left, so the wait ends. The download goes on.
 */
export async function prepareOfflineDictation(
  language: string,
  onProgress: (progress: ModelProgress) => void,
  stopped: () => boolean,
): Promise<LocalReady> {
  let found: LocalDictation;
  try {
    found = await getLocalDictation(language);
  } catch {
    return { error: msg("agent.composer.offline_failed") };
  }
  if (!found.available) return { error: msg("agent.composer.offline_unavailable") };
  if (found.model === "unsupported") {
    const name = languageName(language);
    return { error: formatMsg("agent.composer.offline_language", { language: name }) };
  }
  if (found.model === "ready") return stopped() ? "stopped" : "ready";
  try {
    if (found.model !== "downloading") await downloadLocalDictationModel(language);
    for (;;) {
      if (stopped()) return "stopped";
      found = await getLocalDictation(language);
      if (stopped()) return "stopped";
      if (found.model === "ready") return "downloaded";
      // The user stopped the download in Settings. That is no failure.
      if (found.model === "missing") return "stopped";
      if (found.model !== "downloading") break;
      onProgress({ done: found.done ?? 0, total: found.total ?? 0 });
      await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      return { error: msg("agent.composer.offline_other_download") };
    }
  }
  return { error: msg("agent.composer.offline_download_failed") };
}
