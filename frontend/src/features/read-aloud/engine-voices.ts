import type { VoiceCatalog, VoiceSource } from "@/features/local-engine/types";

/** The user's pick for one source. A null takes the first choice of the source. */
export interface EngineVoice {
  model: string | null;
  voice: string | null;
}
export type EngineVoices = Partial<Record<VoiceSource, EngineVoice>>;
type VoiceModel = VoiceCatalog["models"][number];

/** The models that can read now: a model of this computer needs its files first. */
export const readyModels = ({ models }: VoiceCatalog): VoiceModel[] =>
  models.filter(({ voices, download }) => voices.length > 0 && (!download || download.state === "installed"));

/** The model and voice that read: the pick while it is still there, or else the source's own first choice. */
export function chosenVoice(
  catalog: VoiceCatalog,
  pick: EngineVoice | undefined,
): { model: VoiceModel; voice: string } | null {
  const models = readyModels(catalog);
  const model =
    models.find(({ id }) => id === pick?.model) ??
    models.find(({ id }) => id === catalog.defaultModel) ??
    models[0];
  if (!model) return null;
  return { model, voice: (model.voices.find(({ id }) => id === pick?.voice) ?? model.voices[0]!).id };
}
