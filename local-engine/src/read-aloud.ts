/**
 * T3's voices: three companies with the user's own key, and voice models on this computer.
 * The voices of the Mac stay the default and do not use this file.
 */
import type { Context } from "./context.ts";
import { askEngine, type EngineRequest, openFromEngine } from "./engine-http.ts";
import { requireText } from "./speech.ts";
import { LONG_MS, SpeechDownloads } from "./speech-downloads.ts";
import { LocalChatError, type ReadAloudApi, type SpeechDownload, type VoiceCatalog, type VoiceSource } from "./types.ts";

const SOURCES: readonly VoiceSource[] = ["engine", "xai", "openrouter", "elevenlabs"];
const START_MS = 130_000;
const PREPARE_MS = 120_000;
/** A page that left asks for no more sound. The open answer keeps the voice busy in T3. */
const QUIET_MS = 120_000;
const WORD_TIMING = "word-timing";
const MAX_FORMULAS = 1000;

interface T3Download {
  readonly state: SpeechDownload["state"];
  readonly size: number;
  readonly downloaded?: number;
  readonly linkedFrom?: string;
}
interface T3Catalog {
  readonly defaultModel: string;
  readonly supportsModelSelection: boolean;
  readonly speedAppliedByProvider: boolean;
  readonly wordTimings?: "provider" | "boundary" | "estimated";
  readonly wordTimingModel?: T3Download;
  readonly error?: string;
  readonly models: ReadonlyArray<{
    readonly id: string;
    readonly name: string;
    readonly voices: readonly string[];
    readonly voiceNames?: Readonly<Record<string, string>>;
    readonly languages?: readonly string[];
    readonly recommended?: boolean;
    readonly install?: T3Download;
    readonly speedAppliedByProvider?: boolean;
  }>;
}
interface Sound {
  readonly reader: Promise<ReadableStreamDefaultReader<Uint8Array>>;
  readonly gone: AbortController;
  timer?: NodeJS.Timeout;
}

function pathOf(source: unknown): string {
  if (!SOURCES.includes(source as VoiceSource)) throw new LocalChatError("invalid", "The voices come from engine, xai, openrouter or elevenlabs.");
  return source === "engine" ? "local" : (source as string);
}

export function createReadAloud(context: Context): ReadAloudApi {
  const { connection } = context;
  const ask = <T>(path: string, request?: EngineRequest) => askEngine<T>(connection, `/api/voice/synthesis/${path}`, request);
  const downloads = new SpeechDownloads();
  const sounds = new Map<string, Sound>();

  const toCatalog = (catalog: T3Catalog): VoiceCatalog => ({
    defaultModel: catalog.defaultModel,
    choosesModel: catalog.supportsModelSelection,
    failed: catalog.error !== undefined,
    exactWords: catalog.wordTimings === "provider" || catalog.wordTimingModel?.state === "installed",
    wordTiming: catalog.wordTimingModel ? downloads.toDownload(WORD_TIMING, catalog.wordTimingModel) : null,
    models: catalog.models.map((model) => ({
      id: model.id,
      name: model.name,
      languages: model.languages ?? [],
      recommended: model.recommended === true,
      voices: model.voices.map((id) => ({ id, name: model.voiceNames?.[id] ?? id })),
      setsSpeed: model.speedAppliedByProvider ?? catalog.speedAppliedByProvider,
      download: model.install ? downloads.toDownload(model.id, model.install) : null,
    })),
  });
  const voices = async (source: VoiceSource) => toCatalog(await ask<T3Catalog>(`${pathOf(source)}/models`, { ms: 30_000 }));
  const change = async (action: string, json: unknown, ms = 30_000) => toCatalog(await ask<T3Catalog>(`local/models/${action}`, { json, ms }));
  const modelId = (model: string) => ({ modelId: requireText(model, 160, "The model") });

  function stop(id: string): void {
    const sound = sounds.get(id);
    if (!sound) return;
    sounds.delete(id);
    clearTimeout(sound.timer);
    sound.gone.abort();
  }
  function wait(id: string, sound: Sound): void {
    clearTimeout(sound.timer);
    sound.timer = setTimeout(() => stop(id), QUIET_MS).unref();
  }

  return {
    voices,
    downloadModel(model) {
      const json = modelId(model);
      downloads.start(model, () => ask("local/models/download", { json, ms: LONG_MS }));
      return voices("engine");
    },
    cancelDownload(model) {
      const json = modelId(model);
      downloads.stopped(model);
      return change("cancel", json);
    },
    removeModel: (model) => change("remove", modelId(model)),
    linkModels: (path) => change("link", { path: requireText(path, 4096, "The path") }, LONG_MS),
    prepare: (model) => ask("local/prepare", { json: { model: requireText(model, 160, "The model") }, ms: PREPARE_MS }),

    math({ formulas, language }) {
      const fits = Array.isArray(formulas) && formulas.length <= MAX_FORMULAS && formulas.every((one) => typeof one?.tex === "string" && one.tex.length <= 32_000 && typeof one.display === "boolean");
      if (!fits) throw new LocalChatError("invalid", `The formulas are ${MAX_FORMULAS} or fewer, each with its TeX and its place.`);
      return ask("math", { json: { formulas: formulas.map(({ tex, display }) => ({ tex, display })), language: requireText(language, 16, "The language") } });
    },

    async start({ source, text, model, voice, speed, language, from }) {
      if (typeof speed !== "number" || !(speed >= 0.7 && speed <= 1.5) || (from !== undefined && (!Number.isInteger(from) || from < 0))) {
        throw new LocalChatError("invalid", "The speed is 0.7 to 1.5, and the start is a place in the text.");
      }
      const json = {
        text: requireText(text, 32_000, "The text"),
        model: requireText(model, 160, "The model"),
        voice: requireText(voice, 160, "The voice"),
        speed,
        language: requireText(language, 16, "The language"),
        ...(from === undefined ? {} : { from }),
      };
      const { token: id } = await ask<{ token: string }>(`${pathOf(source)}/stream`, { json, ms: START_MS });
      const gone = new AbortController();
      const path = `/api/voice/synthesis/audio?${new URLSearchParams({ token: id })}`;
      const reader = openFromEngine(connection, path, { ms: LONG_MS, signal: gone.signal }).then(({ body }) => {
        if (!body) throw new LocalChatError("disconnected", "T3 sent no sound.");
        return body.getReader();
      });
      // `audio` tells the page. Without this line a reading that the user stopped first ends the process.
      reader.catch(() => undefined);
      const sound: Sound = { reader, gone };
      sounds.set(id, sound);
      wait(id, sound);
      return { id };
    },
    async audio(id) {
      const sound = sounds.get(id);
      if (!sound) throw new LocalChatError("not_found", "This reading is not open.");
      wait(id, sound);
      try {
        const { value, done } = await (await sound.reader).read();
        if (done) stop(id);
        else if (sounds.get(id) === sound) wait(id, sound);
        return { base64: Buffer.from(value ?? new Uint8Array()).toString("base64"), done };
      } catch (error) {
        stop(id);
        if (error instanceof LocalChatError) throw error;
        throw new LocalChatError("disconnected", "The sound stopped.");
      }
    },
    async timings({ id, after }) {
      if (!Number.isInteger(after) || after < 0) throw new LocalChatError("invalid", "`after` is a number of words.");
      const { words, done, durationSeconds } = await ask<{ words: Awaited<ReturnType<ReadAloudApi["timings"]>>["words"]; done: boolean; durationSeconds?: number }>("timings", {
        json: { token: requireText(id, 4096, "The reading"), after },
        ms: START_MS,
      });
      return { words: words.map(({ start, end, startSeconds, endSeconds }) => ({ start, end, startSeconds, endSeconds })), done, seconds: durationSeconds ?? null };
    },
    async stop(id) {
      stop(id);
    },
  };
}
