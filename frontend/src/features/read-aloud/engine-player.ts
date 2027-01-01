import type { ReadAloudApi, VoiceCatalog, VoiceSource } from "@/features/local-engine/types";
import type { EngineAudio } from "./engine-audio";
import type { Reading, ReadPlace, SayMath } from "./reader";
import type { ReadAloudSettingsValue, ReadSpeed } from "./types";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { chosenVoice } from "./engine-voices.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { languageOf, speechPieces, spokenReply, spokenText } from "./reader.ts";

// The estimate of the words and their early start follow T3 Code
// (packages/client-runtime/src/readAloud.ts). Copyright (c) 2026 T3 Tools Inc., MIT License.

// About four minutes of sound: a company gets, and charges for, no more than this ahead of the ear.
const PART_MAX = 4000;
const WORD_EARLY_SECONDS = 0.06;
const FOLLOW_MS = 50;

type SpokenWord = Awaited<ReturnType<ReadAloudApi["timings"]>>["words"][number];

/** The source has no voice that can read now. */
export class NoVoiceError extends Error {}

export interface EngineVoiceCalls {
  voices: (source: VoiceSource) => Promise<VoiceCatalog>;
  start: ReadAloudApi["start"];
  audio: ReadAloudApi["audio"];
  timings: ReadAloudApi["timings"];
  stop: ReadAloudApi["stop"];
  math?: SayMath;
}

/** The place of each word when only the length of the sound is known: long words and full stops take longer. */
export function estimateWords(text: string, seconds: number): SpokenWord[] {
  const words = [...text.matchAll(/\S+/g)];
  const weights = words.map(
    ([word]) => word.length + 1 + (/[.!?。！？]$/u.test(word) ? 4 : /[,;:，、；：]$/u.test(word) ? 2 : 0),
  );
  const total = weights.reduce((sum, weight) => sum + weight, 0);
  let before = 0;
  return words.map((match, index) => {
    const startSeconds = (before / total) * seconds;
    before += weights[index]!;
    return {
      start: match.index,
      end: match.index + match[0].length,
      startSeconds,
      endSeconds: (before / total) * seconds,
    };
  });
}

interface Part {
  text: string;
  /** Where each piece of the reply starts in the text. `from` is the first letter of the piece that is in it. */
  pieces: Array<{ piece: number; at: number; from: number }>;
}

/** The text from one place of the reply on, as long as one request takes. */
export function partFrom(pieces: readonly string[], piece: number, char: number): Part {
  const part: Part = { text: "", pieces: [] };
  for (let index = piece; index < pieces.length; index += 1) {
    const from = index === piece ? char : 0;
    const words = pieces[index]!.slice(from);
    if (part.text && part.text.length + words.length >= PART_MAX) break;
    const at = part.text ? part.text.length + 1 : 0;
    part.text = part.text ? `${part.text} ${words}` : words;
    part.pieces.push({ piece: index, at, from });
  }
  return part;
}

/** Reads one reply at a time with a voice of the chat engine or of a company. */
export function createEngineReader(
  calls: EngineVoiceCalls,
  openAudio: () => EngineAudio,
  allowSound: () => void,
  onError: (error: unknown) => void,
  pageLanguage: () => string = () => "en",
) {
  const idle: Reading = { id: null, state: "idle", speed: 1 };
  const nowhere: ReadPlace = { pieces: [], piece: 0, char: null };
  let now = idle;
  let place = nowhere;
  const listeners = new Set<() => void>();
  const placeListeners = new Set<() => void>();
  const set = (next: Reading) => {
    now = next;
    for (const listener of listeners) listener();
  };
  const setPlace = (next: ReadPlace) => {
    place = next;
    for (const listener of placeListeners) listener();
  };

  // An answer for an older reading or an older place must not change a newer one.
  let take = 0;
  let closePart: (() => void) | null = null;
  let playing: {
    audio: EngineAudio;
    setsSpeed: boolean;
    madeAt: number;
    seek: (piece: number, char: number) => boolean;
  } | null = null;
  let readFrom: ((piece: number, char: number) => void) | null = null;

  const leavePart = () => {
    take += 1;
    closePart?.();
    closePart = null;
    playing = null;
  };
  const stop = () => {
    leavePart();
    readFrom = null;
    setPlace(nowhere);
    if (now.state !== "idle") set(idle);
  };
  const fail = (error: unknown) => {
    stop();
    onError(error);
  };
  const play = (audio: EngineAudio, mine: number) => {
    audio.play().then(
      () => {
        if (mine === take && now.state === "loading") set({ ...now, state: "playing" });
      },
      (error: unknown) => {
        // A pause before the first sound ends the wait for it with an AbortError.
        if (mine === take && !(error instanceof Error && error.name === "AbortError")) fail(error);
      },
    );
  };
  const applySpeed = () => {
    if (playing) playing.audio.rate(now.speed / (playing.setsSpeed ? playing.madeAt : 1));
  };

  const start = async (id: string, markdown: string, settings: ReadAloudSettingsValue) => {
    stop();
    const { source } = settings;
    // A reply of code alone has nothing to read.
    if (source === "" || !spokenText(markdown, settings.skipCode)) return;
    allowSound();
    const first = take;
    set({ id, state: "loading", speed: settings.speed });
    let choice: ReturnType<typeof chosenVoice>;
    try {
      choice = chosenVoice(await calls.voices(source), settings.voices[source]);
      if (!choice) throw new NoVoiceError();
    } catch (error) {
      if (first === take) fail(error);
      return;
    }
    if (first !== take) return;
    const pieces = speechPieces(await spokenReply(markdown, settings.skipCode, calls.math));
    if (first !== take) return;
    const { model, voice } = choice;
    const language = languageOf(pieces.join(" "), pageLanguage());

    const readPart = async (part: Part, mine: number) => {
      const madeAt = now.speed;
      const { id: reading } = await calls.start({
        source, text: part.text, model: model.id, voice, speed: madeAt, language,
      });
      const release = () => void calls.stop(reading).catch(() => undefined);
      if (mine !== take) return release();
      const audio = openAudio();
      let words: readonly SpokenWord[] = [];
      let exact = true;
      let shown = -1;
      const follow = setInterval(() => {
        const seconds = audio.seconds() + WORD_EARLY_SECONDS;
        const index = words.findLastIndex((word) => word.startSeconds <= seconds);
        const word = words[index];
        if (index === shown || !word) return;
        shown = index;
        const piece = part.pieces.findLast(({ at }) => at <= word.start)!;
        setPlace({ pieces, piece: piece.piece, char: piece.from + word.start - piece.at });
      }, FOLLOW_MS);
      closePart = () => {
        clearInterval(follow);
        audio.close();
        release();
      };
      playing = {
        audio,
        setsSpeed: model.setsSpeed,
        madeAt,
        seek: (piece, char) => {
          // An estimate can be early or late, so a jump to it skips or repeats words.
          const spot = exact && part.pieces.find((entry) => entry.piece === piece && entry.from <= char);
          if (!spot) return false;
          const at = spot.at + char - spot.from;
          const word = words.find((entry) => entry.end > at);
          if (!word || /\s/.test(part.text.slice(Math.min(at, word.start), Math.max(at, word.start)))) return false;
          return audio.seek(word.startSeconds);
        },
      };
      applySpeed();
      const load = async () => {
        for (;;) {
          const { base64, done } = await calls.audio(reading);
          if (mine !== take) return;
          if (base64) audio.push(Uint8Array.from(atob(base64), (letter) => letter.charCodeAt(0)));
          if (done) return audio.end();
        }
      };
      const time = async () => {
        const received: SpokenWord[] = [];
        for (;;) {
          const answer = await calls.timings({ id: reading, after: received.length });
          if (mine !== take) return;
          received.push(...answer.words);
          words = received;
          if (!answer.done) continue;
          if (received.length === 0 && answer.seconds) {
            exact = false;
            words = estimateWords(part.text, answer.seconds);
          }
          return;
        }
      };
      load().catch((error: unknown) => {
        if (mine === take) fail(error);
      });
      // The sound plays on without the marks of the words.
      time().catch(() => undefined);
      if (now.state !== "paused") play(audio, mine);
      await audio.finished;
    };

    const readAll = async (piece: number, char: number) => {
      leavePart();
      let mine = take;
      let next = { piece, char };
      try {
        while (next.piece < pieces.length) {
          const part = partFrom(pieces, next.piece, next.char);
          await readPart(part, mine);
          if (mine !== take) return;
          leavePart();
          mine = take;
          next = { piece: part.pieces.at(-1)!.piece + 1, char: 0 };
          if (next.piece < pieces.length) setPlace({ pieces, ...next, char: null });
        }
        stop();
      } catch (error) {
        if (mine === take) fail(error);
      }
    };
    readFrom = (piece, char) => void readAll(piece, char);
    setPlace({ pieces, piece: 0, char: null });
    readFrom(0, 0);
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
      if (!readFrom || place.pieces[piece] === undefined) return;
      setPlace({ ...place, piece, char });
      if (playing?.seek(piece, char)) {
        if (now.state === "paused") {
          set({ ...now, state: "playing" });
          play(playing.audio, take);
        }
        return;
      }
      set({ ...now, state: "loading" });
      readFrom(piece, char);
    },
    pause: () => {
      if (now.state !== "playing") return;
      set({ ...now, state: "paused" });
      playing?.audio.pause();
    },
    resume: () => {
      if (now.state !== "paused") return;
      set({ ...now, state: "playing" });
      if (playing) play(playing.audio, take);
    },
    setSpeed: (speed: ReadSpeed) => {
      if (now.state === "idle" || now.speed === speed) return;
      set({ ...now, speed });
      applySpeed();
    },
  };
}
