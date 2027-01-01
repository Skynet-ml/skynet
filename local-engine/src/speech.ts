/**
 * T3's speech to text: its own models on this computer, and four companies with the user's own key.
 * Skynet's own offline dictation stays the default and does not use this file.
 */
import type { Context } from "./context.ts";
import { askEngine, type EngineRequest } from "./engine-http.ts";
import { fromModelSelection, toModelSelection } from "./ids.ts";
import { LONG_MS, SpeechDownloads } from "./speech-downloads.ts";
import { SpeechStream } from "./speech-stream.ts";
import { encodeSpeechPcmRequest, WS_METHODS } from "./t3.ts";
import { LocalChatError, type SpeechApi, type SpeechCompany, type SpeechEngine, type SpeechOptions, type SpeechSignInStatus } from "./types.ts";
import { requireModel } from "./writing-rules.ts";

const COMPANIES: readonly SpeechCompany[] = ["openai", "xai", "openrouter", "elevenlabs"];
const KEEP_LOADED = ["never", "immediately", "min_2", "min_5", "min_10", "min_15", "hour_1"];
const TRANSCRIBE_MS = 130_000;
const PREPARE_MS = 120_000;
const MAX_TEXT = 100_000;

type T3Status =
  | { readonly supported: false }
  | {
      readonly supported: true;
      readonly acceleration: string;
      readonly gpuDevices: ReadonlyArray<{ readonly id: string; readonly name: string }>;
      readonly modelUnloadTimeout: Extract<SpeechEngine, { kind: "ready" }>["keepLoaded"];
    };
interface T3Model {
  readonly id: string;
  readonly name: string;
  readonly size: number;
  readonly languages: readonly string[];
  readonly recommended: boolean;
  readonly supportsStreaming: boolean;
  readonly supportsTranslation: boolean;
  readonly active: boolean;
  readonly state: "downloadable" | "downloading" | "verifying" | "installed";
  readonly downloaded?: number;
  readonly linkedFrom?: string;
}

export const requireText = (value: unknown, longest: number, name: string): string => {
  if (typeof value !== "string" || !value.trim() || value.length > longest) throw new LocalChatError("invalid", `${name} is a text of 1 to ${longest} characters.`);
  return value;
};

function requireCompany(company: unknown): SpeechCompany {
  if (!COMPANIES.includes(company as SpeechCompany)) throw new LocalChatError("invalid", "The company is openai, xai, openrouter or elevenlabs.");
  return company as SpeechCompany;
}

export function createSpeech(context: Context): SpeechApi {
  const { connection } = context;
  const ask = <T>(path: string, request?: EngineRequest) => askEngine<T>(connection, `/api/voice/${path}`, request);
  const downloads = new SpeechDownloads();
  const streams = new Map<string, SpeechStream>();

  async function engine(): Promise<SpeechEngine> {
    const status = await ask<T3Status>("status");
    if (!status.supported) return { kind: "unsupported" };
    const { models } = await ask<{ models: readonly T3Model[] }>("models");
    return {
      kind: "ready",
      acceleration: status.acceleration,
      devices: status.gpuDevices.map(({ id, name }) => ({ id, name })),
      keepLoaded: status.modelUnloadTimeout,
      models: models.map((model) => ({
        id: model.id,
        name: model.name,
        languages: model.languages,
        recommended: model.recommended,
        live: model.supportsStreaming,
        translates: model.supportsTranslation,
        active: model.active,
        ...downloads.toDownload(model.id, model),
      })),
    };
  }
  const change = async (path: string, json: unknown, ms?: number) => {
    await ask(path, { json, ...(ms ? { ms } : {}) });
    return engine();
  };
  const modelId = (model: string) => ({ modelId: requireText(model, 160, "The model") });

  /** T3's words of dictation come on top, as in its own client. */
  const words = async () => (await connection.call(WS_METHODS.serverGetSettings, {})).speechProjectCustomWords;
  async function toOptions({ language, removeHesitation, skipSilence, toEnglish, correctionWord }: SpeechOptions) {
    const flags = [removeHesitation, skipSilence, toEnglish];
    if (typeof language !== "string" || language.length < 2 || language.length > 16 || flags.some((flag) => typeof flag !== "boolean") || typeof correctionWord !== "string" || correctionWord.length > 50) {
      throw new LocalChatError("invalid", "The options of the speech are not complete.");
    }
    return {
      speechLanguage: language,
      speechTranslateToEnglish: toEnglish,
      speechCustomWords: await words(),
      speechRemoveFillerWords: removeHesitation,
      ...(correctionWord.trim() ? { speechCorrectionWord: correctionWord.trim() } : {}),
      speechSilenceFiltering: skipSilence,
    };
  }
  const audio = (data: unknown): Uint8Array => {
    if (!(data instanceof Uint8Array) || data.byteLength === 0 || data.byteLength % 2 !== 0) throw new LocalChatError("invalid", "The sound is 16-bit samples.");
    return data;
  };
  function stream(id: string): SpeechStream {
    const found = streams.get(id);
    if (!found) throw new LocalChatError("not_found", "This take is not open.");
    return found;
  }

  return {
    engine,
    downloadModel(model) {
      const json = modelId(model);
      downloads.start(model, () => ask("models/download", { json, ms: LONG_MS }));
      return engine();
    },
    cancelDownload(model) {
      const json = modelId(model);
      downloads.stopped(model);
      return change("models/cancel", json);
    },
    removeModel: (model) => change("models/remove", modelId(model)),
    useModel: (model) => change("models/select", modelId(model)),
    linkModels: (path) => change("models/link", { path: requireText(path, 4096, "The path") }, LONG_MS),
    setAcceleration(acceleration) {
      if (typeof acceleration !== "string" || !/^(auto|cpu|gpu:.{1,490})$/.test(acceleration)) throw new LocalChatError("invalid", "The acceleration is auto, cpu or gpu: with a device.");
      return change("acceleration", { acceleration });
    },
    setKeepLoaded(timeout) {
      if (!KEEP_LOADED.includes(timeout)) throw new LocalChatError("invalid", "This time is not in the list.");
      return change("model-unload-timeout", { timeout });
    },
    prepare: () => ask("models/prepare", { json: {}, ms: PREPARE_MS }),
    unload: () => ask("models/unload", { json: {} }),

    async keys() {
      const keys = await ask<Partial<Record<SpeechCompany, boolean>>>("cloud/keys");
      return { openai: keys.openai === true, xai: keys.xai === true, openrouter: keys.openrouter === true, elevenlabs: keys.elevenlabs === true };
    },
    saveKey(company, key) {
      const text = typeof key === "string" ? key.trim() : "";
      if (!/^[!-~]{1,4096}$/.test(text)) throw new LocalChatError("invalid", "The key is a text without spaces.");
      return ask(`cloud/${requireCompany(company)}/key`, { json: { key: text } });
    },
    removeKey: (company) => ask(`cloud/${requireCompany(company)}/key`, { json: { key: null } }),
    async startSignIn(byCode) {
      // T3 takes plain http only from `localhost`. Without an address to come back to, OpenRouter shows a code.
      const callbackUrl = byCode ? null : `http://localhost:${new URL(connection.http.baseUrl).port}/api/voice/cloud/openrouter/callback`;
      const { authorizationUrl, state } = await ask<{ authorizationUrl: string; state: string }>("cloud/openrouter/sign-in", { json: { callbackUrl } });
      return { url: authorizationUrl, state };
    },
    async signInStatus(state) {
      return (await ask<{ status: SpeechSignInStatus }>("cloud/openrouter/sign-in/status", { json: { state: requireText(state, 128, "The state") } })).status;
    },
    finishSignIn: ({ state, code }) =>
      ask("cloud/openrouter/sign-in/code", { json: { state: requireText(state, 512, "The state"), code: requireText(code, 4096, "The code").trim() }, ms: 60_000 }),
    async openRouterModels() {
      const { models } = await ask<{ models: ReadonlyArray<{ id: string; name: string }> }>("cloud/openrouter/models", { ms: 30_000 });
      return models.map(({ id, name }) => ({ id, name }));
    },

    async transcribe({ by, model, options, data }) {
      const path = by === "engine" ? "transcribe" : `cloud/${requireCompany(by)}/transcribe`;
      const query = by === "openrouter" && model ? `?${new URLSearchParams({ model: requireText(model, 160, "The model") })}` : "";
      const bytes = encodeSpeechPcmRequest({ s16le: audio(data) }, await toOptions(options));
      const { text } = await ask<{ text: string }>(path + query, { bytes, ms: TRANSCRIBE_MS });
      return { text };
    },
    async startLive(options) {
      const opened = await SpeechStream.open(connection, await toOptions(options));
      const id = crypto.randomUUID();
      streams.set(id, opened);
      opened.closed.then(() => streams.delete(id));
      return { id };
    },
    sendLive: ({ id, data }) => stream(id).send(audio(data)),
    async finishLive(id) {
      const taken = stream(id);
      streams.delete(id);
      return taken.finish();
    },
    async stopLive(id) {
      streams.get(id)?.stop();
      streams.delete(id);
    },

    async cleanUpModel() {
      const { speechPostProcessingModelSelection: selection } = await connection.call(WS_METHODS.serverGetSettings, {});
      return { model: selection ? fromModelSelection(selection) : null };
    },
    async setCleanUpModel(model) {
      const selection = model === undefined ? null : toModelSelection(requireModel(model));
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: { speechPostProcessingModelSelection: selection } });
    },
    async cleanUp({ text, draft, at, instructions, correctionWord }) {
      if (typeof draft !== "string" || draft.length > MAX_TEXT || !Number.isInteger(at) || at < 0 || typeof instructions !== "string" || instructions.length > 10_000 || typeof correctionWord !== "string" || correctionWord.length > 50) {
        throw new LocalChatError("invalid", "The text to clean up is not complete.");
      }
      const json = {
        transcript: requireText(text, MAX_TEXT, "The words"),
        draft: { text: draft, selection: { start: Math.min(at, draft.length), end: Math.min(at, draft.length) } },
        options: {
          speechCustomWords: await words(),
          speechPostProcessingPrompt: { mode: instructions.trim() ? "custom" : "default", customInstructions: instructions.trim() },
          ...(correctionWord.trim() ? { speechCorrectionWord: correctionWord.trim() } : {}),
        },
      };
      const cleaned = await ask<{ text: string }>("post-process", { json, ms: TRANSCRIBE_MS });
      return { text: cleaned.text };
    },
  };
}
