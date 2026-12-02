import type {
  BlackboxShinkaParentSelection,
  BlackboxShinkaSettings,
} from "@/shared/types/api";
import type { OptimizerChoice } from "@/shared/types/unified-run";

/**
 * ShinkaEvolve's defaults, mirroring `BlackboxShinkaSettings` on the backend.
 * The three attempt counts are not pinned by the contract; they follow the
 * upstream `EvolutionConfig` defaults.
 */
export const DEFAULT_SHINKA_SETTINGS: Readonly<BlackboxShinkaSettings> = {
  editor: "single_call",
  num_islands: 2,
  migration_interval: 10,
  migration_rate: 0,
  parent_selection: "weighted",
  parent_selection_lambda: 10,
  exploitation_alpha: 1,
  exploitation_ratio: 0.2,
  num_beams: 5,
  max_patch_resamples: 3,
  archive_size: 40,
  num_archive_inspirations: 1,
  num_top_k_inspirations: 1,
  elite_selection_ratio: 0.3,
  use_text_feedback: true,
  novelty: false,
  code_embed_sim_threshold: 0.99,
  max_novelty_attempts: 3,
  meta_notes: true,
  meta_rec_interval: 10,
  meta_max_recommendations: 5,
  max_parallel_evaluations: 2,
  max_parallel_proposals: 2,
};

/** The numeric settings, each with a stepper of its own. */
export type ShinkaStepperField = {
  [K in keyof BlackboxShinkaSettings]: BlackboxShinkaSettings[K] extends number ? K : never;
}[keyof BlackboxShinkaSettings];

/** The inclusive ranges the backend validates, with the step the panel's steppers move by. */
export const SHINKA_LIMITS: Readonly<
  Record<ShinkaStepperField, { min: number; max: number; step: number }>
> = {
  num_islands: { min: 1, max: 8, step: 1 },
  migration_interval: { min: 1, max: 100, step: 1 },
  migration_rate: { min: 0, max: 1, step: 0.05 },
  parent_selection_lambda: { min: 0.1, max: 100, step: 0.5 },
  exploitation_alpha: { min: 0, max: 10, step: 0.1 },
  exploitation_ratio: { min: 0, max: 1, step: 0.05 },
  num_beams: { min: 1, max: 20, step: 1 },
  max_patch_resamples: { min: 1, max: 10, step: 1 },
  archive_size: { min: 1, max: 500, step: 5 },
  num_archive_inspirations: { min: 0, max: 10, step: 1 },
  num_top_k_inspirations: { min: 0, max: 10, step: 1 },
  elite_selection_ratio: { min: 0, max: 1, step: 0.05 },
  code_embed_sim_threshold: { min: 0.5, max: 1, step: 0.01 },
  max_novelty_attempts: { min: 1, max: 10, step: 1 },
  meta_rec_interval: { min: 1, max: 100, step: 1 },
  meta_max_recommendations: { min: 1, max: 20, step: 1 },
  max_parallel_evaluations: { min: 1, max: 8, step: 1 },
  max_parallel_proposals: { min: 1, max: 8, step: 1 },
};

/** The knobs each parent-selection strategy reads; the panel shows only those. */
export const PARENT_SELECTION_FIELDS: Readonly<
  Record<BlackboxShinkaParentSelection, readonly ShinkaStepperField[]>
> = {
  weighted: ["parent_selection_lambda"],
  power_law: ["exploitation_alpha", "exploitation_ratio"],
  beam_search: ["num_beams"],
};

/** How many optimization models ShinkaEvolve takes beyond the first. */
export const MAX_EXTRA_OPTIMIZATION_MODELS = 4;

/** Whether the choice takes extra optimization models: only ShinkaEvolve samples from a pool. */
export function takesExtraModels(choice: OptimizerChoice): boolean {
  return choice === "shinka_evolve";
}
