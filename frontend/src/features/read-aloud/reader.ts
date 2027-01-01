import type { EngineVoice, EngineVoices } from "./engine-voices";
import type { ReadAloudSettingsValue, ReadSpeed, ReadState, SystemVoice } from "./types";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { READ_SPEEDS, VOICE_SOURCES } from "./types.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { mathWords, type SpeechLanguage } from "./math-words.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { DISPLAY_MATH_LANG, INLINE_MATH_MARK, isMathFence, prepareMath } from "../../shared/ui/agent/markdown-source.ts";

// The way of reading follows T3 Code (apps/web/src/speech/readAloud.ts).
// Copyright (c) 2026 T3 Tools Inc., MIT License.

const STORAGE_KEY = "skynet:read-aloud";
const PIECE_MAX = 300;

export const READ_ALOUD_DEFAULTS: ReadAloudSettingsValue = {
  enabled: false,
  voice: null,
  source: "",
  voices: {},
  speed: 1,
  skipCode: true,
};

function savedVoices(saved: unknown): EngineVoices {
  const all = (saved ?? {}) as Record<string, Partial<EngineVoice> | undefined>;
  const text = (value: unknown) => (typeof value === "string" ? value : null);
  return Object.fromEntries(
    VOICE_SOURCES.filter((source) => all[source]).map((source) => [
      source,
      { model: text(all[source]?.model), voice: text(all[source]?.voice) },
    ]),
  );
}

export function loadReadAloudSettings(): ReadAloudSettingsValue {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}") ?? {};
    return {
      enabled: saved.enabled === true,
      voice: typeof saved.voice === "string" ? saved.voice : null,
      source: VOICE_SOURCES.find((source) => source === saved.source) ?? "",
      voices: savedVoices(saved.voices),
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

// Apple's names of the key symbols in shortcuts such as ⌘K.
const KEY_NAMES: Record<string, string> = {
  "⌘": "Command",
  "⌥": "Option",
  "⇧": "Shift",
  "⌃": "Control",
  "⎋": "Escape",
  "⏎": "Return",
  "↵": "Return",
  "⌤": "Enter",
  "⌫": "Delete",
  "⌦": "Forward Delete",
  "⇥": "Tab",
  "⇪": "Caps Lock",
  "⇞": "Page Up",
  "⇟": "Page Down",
  "↑": "Up",
  "↓": "Down",
  "←": "Left",
  "→": "Right",
};
// An arrow is a key only after a modifier; elsewhere, as in "a → b", the voice reads it.
const KEYS = /[⌘⌥⇧⌃]+[↑↓←→]?|[⎋⏎↵⌤⌫⌦⇥⇪⇞⇟]/gu;
const FILE_PATH = /^(?:[\w.@~-]*\/)+([\w.@-]+\.\w{1,8})(?::(\d+)(?:-(\d+))?)?$/;
// A host with one short path segment, such as `t3.codes/docs`, is read whole.
const SHORT_URL = 32;

const LINE_WORDS = {
  en: { line: "line", lines: "lines", to: "to" },
  // eslint-disable-next-line no-restricted-syntax -- words that the voice speaks, not interface text
  he: { line: "שורה", lines: "שורות", to: "עד" },
};

/** A file path as its name and lines; other code as it is. */
function spokenCode(code: string, language: SpeechLanguage): string {
  const [, name, from, to] = FILE_PATH.exec(code) ?? [];
  if (!name) return code;
  const words = LINE_WORDS[language];
  if (!from) return name;
  return to ? `${name} ${words.lines} ${from} ${words.to} ${to}` : `${name} ${words.line} ${from}`;
}

/** A bare web address as its short form, or else its host. */
function spokenUrl(all: string): string {
  // A full stop at the end belongs to the sentence.
  const [, url = all, end = ""] = /^(.*?)([.,;:!?)]*)$/.exec(all) ?? [];
  try {
    const { host, pathname, search, hash } = new URL(url);
    const name = host.replace(/^www\./, "");
    const short = `${name}${pathname.replace(/\/$/, "")}`;
    const plain = !search && !hash && short.length <= SHORT_URL && short.split("/").length <= 2;
    return (plain ? short : name) + end;
  } catch {
    return all;
  }
}

const HEBREW = /[\u0590-\u05FF]/;

/** The engine's words for the formulas of a reply. Null for TeX that it cannot read. */
export type SayMath = (
  formulas: Array<{ tex: string; display: boolean }>,
) => Promise<ReadonlyArray<string | null>>;

/** The engine takes no more formulas in one request. */
const FORMULAS_MAX = 1000;

/**
 * The words of a Markdown reply, without its marks. `say` gives the words of a formula;
 * without an answer, the small table of the app does.
 */
export function spokenText(
  markdown: string,
  skipCode: boolean,
  say: (tex: string, display: boolean) => string | undefined = () => undefined,
): string {
  const language: SpeechLanguage = HEBREW.test(markdown) ? "he" : "en";
  const formula = (tex: string, display: boolean) =>
    say(tex.trim(), display) ?? mathWords(tex, language);
  return prepareMath(markdown)
    .replace(
      /^ {0,3}(`{3,}|~{3,})([^\n]*)\n([\s\S]*?)(?:^ {0,3}\1[^\n]*$|(?![\s\S]))/gm,
      (_all, _mark, info: string, code: string) =>
        info.trim() === DISPLAY_MATH_LANG || isMathFence(info.trim())
          ? `${formula(code, true)}\n`
          : skipCode
            ? ""
            : code,
    )
    .replace(/(`+)([^`\n]+)\1/g, (_all, _ticks, code: string) => {
      const text = code.trim();
      return text.startsWith(INLINE_MATH_MARK)
        ? formula(text.slice(INLINE_MATH_MARK.length), false)
        : spokenCode(text, language);
    })
    .replace(/!?\[([^\]]*)\]\([^)\s]*(?:\s+"[^"]*")?\)/g, "$1")
    .replace(/<?(https?:\/\/[^\s<>]+)>?/g, (_all, url: string) => spokenUrl(url))
    .replace(/^\s*\|?(?:\s*:?-{3,}:?\s*\|?)+\s*$/gm, "")
    .replace(/^\s*(?:#{1,6}|>|[-*+])\s+/gm, "")
    .replace(/\*\*|__|~~|`/g, "")
    .replace(/(^|\s)\*(\S[^*\n]*)\*/g, "$1$2")
    .replace(/\s*\|\s*/g, " ")
    .replace(KEYS, (keys) => ` ${Array.from(keys, (key) => KEY_NAMES[key]).join(" ")} `)
    .replace(/[ \t]{2,}/g, " ")
    .replace(/ +$| +(?=[.,;:!?])/gm, "")
    .replace(/\n{2,}/g, "\n")
    .trim();
}

/** Like {@link spokenText}, with the engine's words for the formulas while the engine is on. */
export async function spokenReply(
  markdown: string,
  skipCode: boolean,
  sayMath: SayMath | undefined,
): Promise<string> {
  const keyOf = (tex: string, display: boolean) => `${display} ${tex}`;
  const found = new Map<string, { tex: string; display: boolean }>();
  const own = spokenText(markdown, skipCode, (tex, display) => {
    found.set(keyOf(tex, display), { tex, display });
    return undefined;
  });
  // The engine has no Hebrew words for formulas.
  if (!sayMath || found.size === 0 || HEBREW.test(markdown)) return own;
  const formulas = [...found.values()].slice(0, FORMULAS_MAX);
  try {
    const words = await sayMath(formulas);
    const said = new Map(
      formulas.map(({ tex, display }, index) => [keyOf(tex, display), words[index] || tex]),
    );
    return spokenText(markdown, skipCode, (tex, display) => said.get(keyOf(tex, display)));
  } catch {
    return own;
  }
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

/** The language that a text is read in: two letters. */
export const languageOf = (text: string, page: string) =>
  HEBREW.test(text) ? "he" : /[A-Za-z]/.test(text) ? "en" : page;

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

/** What is spoken now. It changes with each word, so it is apart from {@link Reading}. */
export interface ReadPlace {
  /** The reply in the pieces the voice gets, one after the other. */
  pieces: readonly string[];
  /** The index of the piece now. */
  piece: number;
  /** Where the word now starts in its piece; null until the voice names a word. */
  char: number | null;
}

/** Reads one reply at a time with the voices of the operating system. */
export function createReader(
  synth: () => SpeechSynthesis | undefined,
  onError: () => void,
  pageLanguage: () => string = () => "en",
  sayMath?: SayMath,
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
  const nowhere: ReadPlace = { pieces: [], piece: 0, char: null };
  let place = nowhere;
  const placeListeners = new Set<() => void>();
  const setPlace = (next: ReadPlace) => {
    place = next;
    for (const listener of placeListeners) listener();
  };
  let respeak: (() => void) | null = null;

  const stop = () => {
    run += 1;
    respeak = null;
    setPlace(nowhere);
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
    // A reply of code alone has nothing to read.
    if (!spokenText(markdown, settings.skipCode)) return;
    const engine = synth();
    if (!engine) return fail();
    set({ id, state: "loading", speed: settings.speed });
    const voices = await loadedVoices(engine);
    const pieces = speechPieces(await spokenReply(markdown, settings.skipCode, sayMath));
    if (mine !== run) return;
    const voice = pickVoice(voices, settings.voice, languageOf(pieces.join(" "), pageLanguage()));
    if (!voice) return fail();
    setPlace({ pieces, piece: 0, char: null });
    let take = 0;
    // Chrome drops the events of an utterance that nothing refers to.
    let current: SpeechSynthesisUtterance | null = null;
    const speak = () => {
      const mineTake = (take += 1);
      const piece = pieces[place.piece];
      if (piece === undefined) {
        current = null;
        return stop();
      }
      const live = (then: () => void) => () => {
        if (mine === run && mineTake === take) then();
      };
      // A new speed and a jump start in the middle of a piece.
      const from = place.char ?? 0;
      current = new SpeechSynthesisUtterance(piece.slice(from));
      current.voice = voice;
      current.lang = voice.lang;
      current.rate = now.speed;
      current.onstart = live(() => {
        if (now.state === "loading") set({ ...now, state: "playing" });
      });
      current.onboundary = (event) => {
        if (event.name === "sentence") return;
        live(() => setPlace({ ...place, char: from + event.charIndex }))();
      };
      current.onend = live(() => {
        setPlace({ pieces, piece: place.piece + 1, char: null });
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
    place: () => place,
    onPlace: (listener: () => void) => {
      placeListeners.add(listener);
      return () => void placeListeners.delete(listener);
    },
    start,
    stop,
    /** Go on from another word of the same reply; a pause ends. */
    seek: (piece: number, char: number) => {
      if (!respeak || place.pieces[piece] === undefined) return;
      setPlace({ ...place, piece, char });
      if (now.state === "paused") set({ ...now, state: "playing" });
      respeak();
      synth()?.resume();
    },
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
