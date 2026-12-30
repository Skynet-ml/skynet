"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import {
  createReader,
  loadReadAloudSettings,
  READ_ALOUD_DEFAULTS,
  saveReadAloudSettings,
  systemVoices,
} from "./reader";
import type { ReadAloudSettingsValue, SystemVoice } from "./types";

/** One reader for the page, so a new reading stops the one before it. */
export const reader = createReader(
  () => window.speechSynthesis,
  () => toast.error(msg("read_aloud.failed")),
  () => getActiveIntlLocale().slice(0, 2),
);

export const useReading = () =>
  React.useSyncExternalStore(reader.subscribe, reader.reading, reader.reading);

let settings: ReadAloudSettingsValue | null = null;
const listeners = new Set<() => void>();
const watch = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

export const readAloudSettings = () => (settings ??= loadReadAloudSettings());

export const useReadAloudSettings = () =>
  React.useSyncExternalStore(watch, readAloudSettings, () => READ_ALOUD_DEFAULTS);

export function changeReadAloudSettings(change: Partial<ReadAloudSettingsValue>): void {
  settings = { ...readAloudSettings(), ...change };
  saveReadAloudSettings(settings);
  if (!settings.enabled) reader.stop();
  for (const listener of listeners) listener();
}

export function useSystemVoices(): SystemVoice[] {
  const [voices, setVoices] = React.useState<SystemVoice[]>([]);
  React.useEffect(() => {
    const synth = window.speechSynthesis;
    if (!synth) return;
    // Chromium loads the voices after the first question.
    const load = () => setVoices(systemVoices(synth));
    load();
    synth.addEventListener("voiceschanged", load);
    return () => synth.removeEventListener("voiceschanged", load);
  }, []);
  return voices;
}
