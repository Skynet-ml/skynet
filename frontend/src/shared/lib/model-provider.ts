import type { CatalogModel } from "../types/api";

// OpenRouter vendor segments spelled differently from the brand mark's slug.
const BRAND_SLUGS: Record<string, string> = {
  "x-ai": "xai",
  "z-ai": "zai",
  mistralai: "mistral",
  "meta-llama": "meta",
  // The Mac's own CLIs are transport too: the mark is the company behind the model.
  "claude-code": "anthropic",
  "codex-cli": "openai",
};

/**
 * Company slug for a routed model id, in the vocabulary `ProviderLogo` reads.
 *
 * The OpenRouter prefix is transport, not brand, so it is skipped when a
 * company segment follows it.
 */
export function modelProviderSlug(id: string): string {
  const parts = id.split("/");
  const slug = (parts[0] === "openrouter" && parts.length > 2 ? parts[1] : parts[0]) ?? id;
  return BRAND_SLUGS[slug] ?? slug;
}

// Model families by name, for a model whose id names its host and not its lab
// (Qwen on Cerebras, GLM on a custom endpoint). First match wins.
const MODEL_FAMILIES: ReadonlyArray<readonly [RegExp, string]> = [
  // The Claude CLI names a subagent's model by bare alias ("sonnet").
  [/claude|fable|mythos|^(sonnet|opus|haiku)$/, "anthropic"],
  [/gpt|codex|(^|[/-])o[1345](-|$)/, "openai"],
  [/gemini|gemma/, "google"],
  [/grok/, "xai"],
  [/glm/, "zai"],
  [/deepseek/, "deepseek"],
  [/llama/, "meta"],
  [/qwen|qwq/, "qwen"],
  [/mistral|mixtral|codestral|devstral|magistral|ministral|pixtral/, "mistral"],
  [/kimi|moonshot/, "moonshot"],
  [/minimax/, "minimax"],
  [/mimo/, "xiaomi"],
  [/(^|\/)command-/, "cohere"],
  [/nemotron/, "nvidia"],
  [/hunyuan/, "tencent"],
  [/(^|[/-])ergo-/, "amazon"],
];

/**
 * Lab slug for a model id by its model name, or null when no known family
 * matches. The host prefix (and a saved key's `<provider>::`) is skipped, so
 * `cerebras/qwen-3-32b` reads as Qwen.
 */
export function modelFamilySlug(id: string): string | null {
  const name = (id.split("::").pop() ?? id).toLowerCase();
  const model = name.slice(name.indexOf("/") + 1);
  return MODEL_FAMILIES.find(([family]) => family.test(model))?.[1] ?? null;
}

/** Slug for a model's logo: its family's lab when the name is known, else its provider. */
export function modelLogoSlug(id: string): string {
  return modelFamilySlug(id) ?? modelProviderSlug(id);
}

// Brand names for the picker's lab headers. Not translated: they are names.
export const LAB_NAMES: Record<string, string> = {
  openai: "OpenAI",
  anthropic: "Anthropic",
  google: "Google",
  xai: "xAI",
  zai: "Z.ai",
  deepseek: "DeepSeek",
  meta: "Meta",
  minimax: "MiniMax",
  mistral: "Mistral",
  qwen: "Qwen",
  moonshot: "Moonshot AI",
  moonshotai: "Moonshot AI",
  xiaomi: "Xiaomi",
  cohere: "Cohere",
  "ibm-granite": "IBM Granite",
  nvidia: "NVIDIA",
  reflection: "Reflection AI",
  stepfun: "StepFun",
  tencent: "Tencent",
  thinkingmachines: "Thinking Machines",
  upstage: "Upstage",
};

/** Lab name for a `modelProviderSlug` value; an unknown slug shows as itself. */
export function modelLabName(slug: string): string {
  return LAB_NAMES[slug] ?? slug;
}

type CatalogLike = ReadonlyArray<Pick<CatalogModel, "value" | "display_name">> | null | undefined;

/**
 * Human name for a model id: the catalog's `display_name` when it has one
 * ("Claude Haiku 5.5"), else the id's last segment ("gpt-4o-mini").
 */
export function modelDisplayName(id: string | null | undefined, catalog?: CatalogLike): string {
  if (!id) return "";
  const named = catalog?.find((m) => m.value === id)?.display_name?.trim();
  if (named) return named;
  return id.split("/").pop() || id;
}

/** Catalog flag naming the model a surface runs when the user picks nothing. */
export type DefaultModelFlag = "is_default" | "is_interview_default";

/**
 * The model a surface runs with no pick: the one carrying `flag`, else the
 * general `is_default` (an older backend sends no interview flag), else null.
 */
export function catalogFallbackModel<
  M extends Pick<CatalogModel, "is_default" | "is_interview_default">,
>(models: readonly M[], flag: DefaultModelFlag = "is_default"): M | null {
  return models.find((m) => m[flag]) ?? models.find((m) => m.is_default) ?? null;
}
