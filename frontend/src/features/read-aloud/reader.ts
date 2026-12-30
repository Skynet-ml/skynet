import type { ReadAloudSettingsValue, ReadSpeed, ReadState, SystemVoice } from "./types";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { READ_SPEEDS } from "./types.ts";

// The way of reading follows T3 Code (apps/web/src/speech/readAloud.ts).
// Copyright (c) 2026 T3 Tools Inc., MIT License.

const STORAGE_KEY = "skynet:read-aloud";
const PIECE_MAX = 300;

export const READ_ALOUD_DEFAULTS: ReadAloudSettingsValue = {
  enabled: false,
  voice: null,
  speed: 1,
  skipCode: true,
};

export function loadReadAloudSettings(): ReadAloudSettingsValue {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}") ?? {};
    return {
      enabled: saved.enabled === true,
      voice: typeof saved.voice === "string" ? saved.voice : null,
      speed: READ_SPEEDS.find((speed) => speed === saved.speed) ?? 1,
      skipCode: saved.skipCode !== false,
    };
  } catch {
    return READ_ALOUD_DEFAULTS;
  }
}

export function saveReadAloudSettings(settings: ReadAloudSettingsValue): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(settings));
  } catch {
    // Storage can be full or closed. The choice then holds until the app closes.
  }
}

/** The words of a Markdown reply, without its marks. */
export function spokenText(markdown: string, skipCode: boolean): string {
  return markdown
    .replace(/^ {0,3}(`{3,}|~{3,})[^\n]*\n([\s\S]*?)(?:^ {0,3}\1[^\n]*$|(?![\s\S]))/gm, (_all, _mark, code: string) =>
      skipCode ? "" : code,
    )
    .replace(/!?\[([^\]]*)\]\([^)\s]*(?:\s+"[^"]*")?\)/g, "$1")
    .replace(/^\s*\|?(?:\s*:?-{3,}:?\s*\|?)+\s*$/gm, "")
    .replace(/^\s*(?:#{1,6}|>|[-*+])\s+/gm, "")
    .replace(/\*\*|__|~~|`/g, "")
    .replace(/(^|\s)\*(\S[^*\n]*)\*/g, "$1$2")
    .replace(/\s*\|\s*/g, " ")
    .replace(/\n{2,}/g, "\n")
    .trim();
}

/** Short pieces, so that a new speed starts near the place that plays now. */
export function speechPieces(text: string): string[] {
  return text
    .split(/\n+|(?<=[.!?…])\s+/)
    .flatMap((piece) => piece.match(new RegExp(`.{1,${PIECE_MAX}}(?:\\s|$)|.{1,${PIECE_MAX}}`, "gu")) ?? [])
    .map((piece) => piece.trim())
    .filter(Boolean);
}

/** Only voices that work on this computer: another voice sends the text to a remote service. */
function localVoices(synth: SpeechSynthesis): SpeechSynthesisVoice[] {
  return synth.getVoices().filter((voice) => voice.localService);
}

export function systemVoices(synth: SpeechSynthesis): SystemVoice[] {
  return localVoices(synth).map(({ voiceURI, name }) => ({ id: voiceURI, name }));
}

// Chromium loads the voices after the first question. A computer without voices never reports any.
async function loadedVoices(synth: SpeechSynthesis): Promise<SpeechSynthesisVoice[]> {
  if (synth.getVoices().length === 0)
    await new Promise<void>((resolve) => {
      const finish = () => {
        clearTimeout(timer);
        synth.removeEventListener("voiceschanged", finish);
        resolve();
      };
      const timer = setTimeout(finish, 2_000);
      synth.addEventListener("voiceschanged", finish);
    });
  return localVoices(synth);
}

const languageOf = (text: string, page: string) =>
  /[\u0590-\u05FF]/.test(text) ? "he" : /[A-Za-z]/.test(text) ? "en" : page;

function pickVoice(voices: SpeechSynthesisVoice[], wanted: string | null, language: string) {
  const speaks = voices.filter((voice) => voice.lang.toLowerCase().startsWith(language));
  return (
    voices.find((voice) => voice.voiceURI === wanted) ??
    speaks.find((voice) => voice.default) ??
    speaks[0] ??
    voices.find((voice) => voice.default) ??
    voices[0]
  );
}

export interface Reading {
  /** The reply that is read now. */
  id: string | null;
  state: ReadState;
  speed: ReadSpeed;
}

/** Reads one reply at a time with the voices of the operating system. */
export function createReader(
  synth: () => SpeechSynthesis | undefined,
  onError: () => void,
  pageLanguage: () => string = () => "en",
) {
  const idle: Reading = { id: null, state: "idle", speed: 1 };
  let now = idle;
  // An event of an older reading must not change a newer one.
  let run = 0;
  const listeners = new Set<() => void>();
  const set = (next: Reading) => {
    now = next;
    for (const listener of listeners) listener();
  };
  let respeak: (() => void) | null = null;

  const stop = () => {
    run += 1;
    respeak = null;
    synth()?.cancel();
    if (now.state !== "idle") set(idle);
  };

  const start = async (id: string, markdown: string, settings: ReadAloudSettingsValue) => {
    stop();
    const mine = run;
    const fail = () => {
      stop();
      onError();
    };
    const pieces = speechPieces(spokenText(markdown, settings.skipCode));
    // A reply of code alone has nothing to read.
    if (pieces.length === 0) return;
    const engine = synth();
    if (!engine) return fail();
    set({ id, state: "loading", speed: settings.speed });
    const voices = await loadedVoices(engine);
    if (mine !== run) return;
    const voice = pickVoice(voices, settings.voice, languageOf(pieces.join(" "), pageLanguage()));
    if (!voice) return fail();
    let at = 0;
    let take = 0;
    // Chrome drops the events of an utterance that nothing refers to.
    let current: SpeechSynthesisUtterance | null = null;
    const speak = () => {
      const mineTake = (take += 1);
      const piece = pieces[at];
      if (piece === undefined) {
        current = null;
        return stop();
      }
      const live = (then: () => void) => () => {
        if (mine === run && mineTake === take) then();
      };
      current = new SpeechSynthesisUtterance(piece);
      current.voice = voice;
      current.lang = voice.lang;
      current.rate = now.speed;
      current.onstart = live(() => {
        if (now.state === "loading") set({ ...now, state: "playing" });
      });
      current.onend = live(() => {
        at += 1;
        speak();
      });
      current.onerror = live(fail);
      engine.speak(current);
    };
    respeak = () => {
      // The cancelled piece still sends its events, so its take ends first.
      take += 1;
      engine.cancel();
      speak();
    };
    // A pause outlives a cancel, and a paused engine stays silent.
    engine.resume();
    speak();
  };

  return {
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },
    reading: () => now,
    start,
    stop,
    pause: () => {
      if (now.state !== "playing") return;
      synth()?.pause();
      set({ ...now, state: "paused" });
    },
    resume: () => {
      if (now.state !== "paused") return;
      set({ ...now, state: "playing" });
      synth()?.resume();
    },
    setSpeed: (speed: ReadSpeed) => {
      if (now.state === "idle" || now.speed === speed) return;
      set({ ...now, speed });
      // A voice takes a new speed only with a new piece.
      respeak?.();
    },
  };
}
