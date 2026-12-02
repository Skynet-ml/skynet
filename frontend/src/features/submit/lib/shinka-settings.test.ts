import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const unifiedRunUrl = new URL("../../../shared/types/unified-run.ts", import.meta.url).href;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/types/unified-run") return { shortCircuit: true, url: unifiedRunUrl };
    return nextResolve(specifier, context);
  },
});

const {
  DEFAULT_SHINKA_SETTINGS,
  MAX_EXTRA_OPTIMIZATION_MODELS,
  PARENT_SELECTION_FIELDS,
  SHINKA_LIMITS,
  takesExtraModels,
} = await import("./shinka-settings.ts");

test("defaults match the backend contract", () => {
  assert.deepEqual(
    { ...DEFAULT_SHINKA_SETTINGS },
    {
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
    },
  );
});

test("every default sits inside its range", () => {
  for (const [field, { min, max }] of Object.entries(SHINKA_LIMITS)) {
    const value = DEFAULT_SHINKA_SETTINGS[field as keyof typeof SHINKA_LIMITS];
    assert.ok(value >= min && value <= max, `${field}=${value} outside ${min}..${max}`);
  }
});

test("each parent-selection strategy shows only its own knobs", () => {
  assert.deepEqual(PARENT_SELECTION_FIELDS.weighted, ["parent_selection_lambda"]);
  assert.deepEqual(PARENT_SELECTION_FIELDS.power_law, ["exploitation_alpha", "exploitation_ratio"]);
  assert.deepEqual(PARENT_SELECTION_FIELDS.beam_search, ["num_beams"]);
});

test("extra optimization models go only to ShinkaEvolve, up to the backend limit", () => {
  assert.equal(takesExtraModels("shinka_evolve"), true);
  assert.equal(takesExtraModels("auto"), false);
  assert.equal(takesExtraModels("gepa"), false);
  assert.equal(MAX_EXTRA_OPTIMIZATION_MODELS, 4);
});
