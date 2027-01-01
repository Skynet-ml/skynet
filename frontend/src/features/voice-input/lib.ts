import type { SpeechCompany } from "@/features/local-engine/types";
import { EngineError } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";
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
