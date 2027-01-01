import { EngineError, engineCall } from "@/features/local-engine";
import type { SpeechEngine, SpeechOptions } from "@/features/local-engine/types";
import { readDevicePrefs, type DictationSource } from "@/shared/lib/device-prefs";
import { msg, type MessageKey } from "@/shared/lib/messages";

import { toPcm16, type LiveSocket, type LiveText } from "./live-transcription";

/** The chat engine or a company writes the words, in place of the model that Skynet has. */
export type EngineSource = Exclude<DictationSource, "">;

// The engine takes only this rate.
const SAMPLE_RATE = 16_000;
// A quarter of a second in each request keeps the words quick without a request for each block.
const BATCH_BYTES = SAMPLE_RATE / 2;

// The end of a draft says enough about the words that follow it.
const DRAFT_MAX = 4000;

const REASONS: Record<string, MessageKey> = {
  "missing-key": "agent.composer.speech_key_missing",
  "key-changed": "agent.composer.speech_key_missing",
  "unreadable-key": "agent.composer.speech_key_missing",
  "rejected-key": "agent.composer.speech_key_rejected",
  "rate-limit": "agent.composer.speech_rate_limit",
  "model-unavailable": "agent.composer.speech_model_unavailable",
  "missing-model": "agent.composer.speech_model_missing",
  speech_busy: "agent.composer.speech_busy",
  speech_unavailable: "agent.composer.speech_unsupported",
  off: "agent.composer.speech_engine_off",
  starting: "agent.composer.speech_engine_off",
};

/** Why the engine or the company gave no words, in the user's words. */
export function speechFailure(error: unknown): string {
  if (error instanceof EngineError) {
    const key = REASONS[error.reason ?? ""] ?? REASONS[error.code];
    if (key) return msg(key);
  }
  return msg("agent.composer.transcribe_failed");
}

function speechOptions(source: EngineSource): SpeechOptions {
  const prefs = readDevicePrefs();
  return {
    // The engine finds the language itself when the model or the company does not know this one.
    language: prefs.dictationLanguage || "auto",
    removeHesitation: prefs.removeHesitation,
    skipSilence: prefs.skipSilence,
    toEnglish: source === "engine" && prefs.dictationToEnglish,
    correctionWord: prefs.dictationCleanUp ? prefs.dictationCorrectionWord : "",
  };
}

function toBase64(bytes: Uint8Array): string {
  let text = "";
  for (let at = 0; at < bytes.length; at += 0x8000) {
    text += String.fromCharCode(...bytes.subarray(at, at + 0x8000));
  }
  return btoa(text);
}

/** Checks the source before the microphone opens. Says if the words can come while the user talks. */
export async function prepareEngineDictation(
  source: EngineSource,
): Promise<{ live: boolean } | { error: string }> {
  try {
    if (source !== "engine") {
      const keys = await engineCall<Record<string, boolean>>("speech", "keys");
      if (!keys[source]) return { error: msg("agent.composer.speech_key_missing") };
      if (source === "openrouter" && !readDevicePrefs().dictationRouterModel) {
        return { error: msg("agent.composer.speech_model_missing") };
      }
      return { live: false };
    }
    const engine = await engineCall<SpeechEngine>("speech", "engine");
    if (engine.kind === "unsupported") return { error: msg("agent.composer.speech_unsupported") };
    const model = engine.models.find((one) => one.active && one.state === "installed");
    if (!model) return { error: msg("agent.composer.speech_model_missing") };
    // The model loads while the user talks. A failure shows itself when the words are due.
    void engineCall("speech", "prepare").catch(() => undefined);
    return { live: model.live };
  } catch (error) {
    return { error: speechFailure(error) };
  }
}

/** The recording as the engine takes it: 16 kHz, one channel, 16 bits. */
async function toSpeechPcm(recording: Blob): Promise<Uint8Array> {
  const context = new OfflineAudioContext(1, 1, SAMPLE_RATE);
  const decoded = await context.decodeAudioData(await recording.arrayBuffer());
  const mono = new Float32Array(decoded.length);
  for (let channel = 0; channel < decoded.numberOfChannels; channel += 1) {
    const samples = decoded.getChannelData(channel);
    for (let at = 0; at < mono.length; at += 1) {
      mono[at] = mono[at]! + samples[at]! / decoded.numberOfChannels;
    }
  }
  return new Uint8Array(toPcm16(mono));
}

/** The words of a whole recording. */
export async function transcribeWithEngine(source: EngineSource, recording: Blob): Promise<string> {
  const model = readDevicePrefs().dictationRouterModel;
  const { text } = await engineCall<{ text: string }>("speech", "transcribe", {
    by: source,
    ...(source === "openrouter" && { model }),
    options: speechOptions(source),
    data: toBase64(await toSpeechPcm(recording)),
  });
  return text.trim();
}

/** The words after a text model corrected them. `draft` is the text that they come after. */
export async function cleanUpWords(text: string, draft: string): Promise<string> {
  const prefs = readDevicePrefs();
  const near = draft.slice(-DRAFT_MAX);
  const cleaned = await engineCall<{ text: string }>("speech", "cleanUp", {
    text,
    draft: near,
    at: near.length,
    instructions: prefs.dictationCleanUpInstructions,
    correctionWord: prefs.dictationCorrectionWord,
  });
  return cleaned.text.trim();
}

/** A stream to the engine's own model that acts as a socket. */
export async function openEngineStream(): Promise<LiveSocket> {
  const { id } = await engineCall<{ id: string }>("speech", "startLive", speechOptions("engine"));
  let waiting: Uint8Array[] = [];
  let queued = 0;
  let sending = 0;
  let busy = false;
  let ending = false;
  let closed = false;

  const tell = (message: { text: LiveText; finished?: boolean }) => {
    const event = { data: JSON.stringify(message) } as MessageEvent<string>;
    (socket.onmessage as ((event: MessageEvent<string>) => void) | null)?.(event);
  };
  const lose = () => (socket.onerror as (() => void) | null)?.();

  const pump = async () => {
    if (busy) return;
    busy = true;
    try {
      while (!closed && (queued >= BATCH_BYTES || (ending && queued > 0))) {
        const batch = new Uint8Array(queued);
        let at = 0;
        for (const block of waiting) {
          batch.set(block, at);
          at += block.length;
        }
        waiting = [];
        sending = queued;
        queued = 0;
        const words = await engineCall<{ committed: string; tentative: string }>(
          "speech",
          "sendLive",
          { id, data: toBase64(batch) },
        );
        sending = 0;
        if (!closed) tell({ text: { final: words.committed, partial: words.tentative } });
      }
      if (ending && !closed) {
        const { text } = await engineCall<{ text: string }>("speech", "finishLive", id);
        if (closed) return;
        closed = true;
        tell({ text: { final: text, partial: "" }, finished: true });
      }
    } catch {
      if (!closed) lose();
    } finally {
      busy = false;
    }
  };

  const socket: LiveSocket = {
    get bufferedAmount() {
      return queued + sending;
    },
    onopen: null,
    onmessage: null,
    onerror: null,
    onclose: null,
    send(data) {
      if (typeof data !== "string") {
        const block = new Uint8Array(data as ArrayBuffer);
        waiting.push(block);
        queued += block.length;
      } else if (data === "") {
        ending = true;
      } else if ((JSON.parse(data) as { sample_rate: number }).sample_rate !== SAMPLE_RATE) {
        // The whole recording is converted later, so the take still gets its words.
        queueMicrotask(lose);
        return;
      }
      void pump();
    },
    close() {
      if (closed) return;
      closed = true;
      void engineCall("speech", "stopLive", id).catch(() => undefined);
    },
  };
  return socket;
}
