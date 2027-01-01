"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { engineCall } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { speechFailure } from "@/shared/ui/agent/engine-dictation";
import { allowSound, openAudio } from "./engine-audio";
import { createEngineReader, NoVoiceError } from "./engine-player";
import {
  createReader,
  loadReadAloudSettings,
  READ_ALOUD_DEFAULTS,
  saveReadAloudSettings,
  systemVoices,
} from "./reader";
import type { SayMath } from "./reader";
import type { ReadAloudSettingsValue, SystemVoice } from "./types";

const pageLanguage = () => getActiveIntlLocale().slice(0, 2);

const sayMath: SayMath = async (formulas) =>
  (await engineCall<{ words: Array<string | null> }>("readAloud", "math", { formulas, language: "en" })).words;

const systemReader = createReader(
  () => window.speechSynthesis,
  () => toast.error(msg("read_aloud.failed")),
  pageLanguage,
  sayMath,
);

function engineFailure(error: unknown): string {
  if (error instanceof NoVoiceError) return msg("read_aloud.no_voice");
  const known = speechFailure(error);
  if (known === msg("agent.composer.speech_unsupported")) return msg("read_aloud.engine_unsupported");
  return known === msg("agent.composer.transcribe_failed") ? msg("read_aloud.failed") : known;
}

const engineReader = createEngineReader(
  {
    voices: (source) => engineCall("readAloud", "voices", source),
    start: (input) => engineCall("readAloud", "start", input),
    audio: (id) => engineCall("readAloud", "audio", id),
    timings: (input) => engineCall("readAloud", "timings", input),
    stop: (id) => engineCall("readAloud", "stop", id),
    math: sayMath,
  },
  openAudio,
  allowSound,
  (error) => toast.error(engineFailure(error)),
  pageLanguage,
);

const readers = [systemReader, engineReader];
let active: typeof systemReader = systemReader;
const watchAll = (watch: "subscribe" | "onPlace") => (listener: () => void) => {
  const ends = readers.map((one) => one[watch](listener));
  return () => void ends.forEach((end) => end());
};

/** One reader for the page, so a new reading stops the one before it. */
export const reader: typeof systemReader = {
  subscribe: watchAll("subscribe"),
  onPlace: watchAll("onPlace"),
  reading: () => active.reading(),
  place: () => active.place(),
  start: (id, markdown, chosen) => {
    active.stop();
    active = chosen.source ? engineReader : systemReader;
    return active.start(id, markdown, chosen);
  },
  stop: () => active.stop(),
  seek: (piece, char) => active.seek(piece, char),
  pause: () => active.pause(),
  resume: () => active.resume(),
  setSpeed: (speed) => active.setSpeed(speed),
};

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
