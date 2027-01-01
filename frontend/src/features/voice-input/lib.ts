import type { SpeechCompany } from "@/features/local-engine/types";
import { EngineError } from "@/features/local-engine";
import type { DictationSource } from "@/shared/lib/device-prefs";
import { formatMsg, msg } from "@/shared/lib/messages";
import { speechFailure } from "@/shared/ui/agent/engine-dictation";

export const COMPANY_NAMES: Record<SpeechCompany, string> = {
  openai: "OpenAI",
  xai: "xAI",
  openrouter: "OpenRouter",
  elevenlabs: "ElevenLabs",
};

/** The languages that the engine can name to every company. */
export const COMPANY_LANGUAGES =
  "ar bg ca cs da de el en es fa fi fr hi hr hu id it ja ko mk ms nl pl pt ro ru sk sv th tr uk ur vi zh".split(
    " ",
  );

/** Why a change of the models or of a key did not work. */
export function modelFailure(error: unknown): string {
  const reason = error instanceof EngineError ? (error.reason ?? error.code) : "";
  if (reason === "speech_busy") return msg("speech.models.busy");
  if (reason === "speech_model_unmatched") return msg("speech.models.unmatched");
  if (reason === "expired" || reason === "rejected") return msg("speech.sign_in.failed");
  const known = speechFailure(error);
  return known === msg("agent.composer.transcribe_failed") ? msg("speech.change_failed") : known;
}

/** Who writes the words of this source, and where the recording goes. */
export function sourceHint(source: DictationSource): string {
  if (source === "") return msg("speech.source.own_hint");
  if (source === "engine") return msg("speech.source.engine_hint");
  if (source === "openrouter") return msg("speech.source.openrouter_hint");
  return formatMsg("speech.source.company_hint", { company: COMPANY_NAMES[source] });
}
