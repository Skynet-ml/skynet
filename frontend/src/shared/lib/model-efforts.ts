import { msg } from "@/shared/lib/messages";

// Effort vocabularies are per-API, not universal, and providers silently
// clamp or reject levels outside their documented ladder. The catalog
// carries each model's exact ladder from OpenRouter (BYOK models borrow their
// OpenRouter twin's); these family ladders only cover ids the catalog could
// not describe, such as while the probe is down.
const DEFAULT_EFFORTS = ["low", "medium", "high"] as const;
const OPENAI_EFFORTS = ["none", "low", "medium", "high", "xhigh"] as const;
const ANTHROPIC_EFFORTS = ["low", "medium", "high", "xhigh", "max"] as const;

interface EffortSource {
  value: string;
  reasoning_efforts?: string[] | null;
}

/** The reasoning-effort ladder a model actually supports, weakest first.
 * Prefers the catalog's per-model ladder when ``models`` knows the id. */
export function effortsFor(
  model: string | null,
  models?: readonly EffortSource[] | null,
): readonly string[] {
  if (!model) return DEFAULT_EFFORTS;
  const fromCatalog = models?.find((m) => m.value === model)?.reasoning_efforts;
  if (fromCatalog) return fromCatalog;
  if (model.includes("anthropic/claude")) return ANTHROPIC_EFFORTS;
  // Matches both direct ids and OpenRouter-prefixed ones ("openrouter/openai/…").
  if (model.includes("openai/")) return OPENAI_EFFORTS;
  return DEFAULT_EFFORTS;
}

/** Whether a model can use the shared reasoning-effort slider. */
export function supportsEffortSlider(model: EffortSource & { supports_thinking?: boolean }): boolean {
  return !!model.supports_thinking && effortsFor(model.value, [model]).some(
    (level) => level !== "none" && EFFORT_ORDER.includes(level),
  );
}

/** Each effort level that the server accepts, weakest first. Only a local CLI's model lists the levels above "max". */
export const EFFORT_ORDER = [
  "none", "minimal", "low", "medium", "high", "xhigh", "max", "ultrathink", "ultra", "persistent",
];

interface UnpickedEffortSource {
  reasoning_efforts?: string[] | null;
  default_reasoning_effort?: string | null;
  reasoning_default_enabled?: boolean | null;
}

/** The effort the backend sends a model when none is picked (mirrors
 * ``unpicked_effort``): the catalog default for a default-on thinker, the
 * lowest level from "low" up for an opt-in thinker, else null. */
export function unpickedEffort(model: UnpickedEffortSource | null | undefined): string | null {
  if (!model) return null;
  if (model.reasoning_default_enabled) return model.default_reasoning_effort ?? null;
  const floor = EFFORT_ORDER.indexOf("low");
  return (model.reasoning_efforts ?? []).find((e) => EFFORT_ORDER.indexOf(e) >= floor) ?? null;
}

/** Localized display label for a reasoning-effort level. */
export function effortLabel(level: string): string {
  switch (level) {
    case "none":
      return msg("agent.model_menu.effort_none");
    case "minimal":
      return msg("agent.model_menu.effort_minimal");
    case "low":
      return msg("agent.model_menu.effort_low");
    case "medium":
      return msg("agent.model_menu.effort_medium");
    case "high":
      return msg("agent.model_menu.effort_high");
    case "xhigh":
      return msg("agent.model_menu.effort_xhigh");
    case "persistent":
      return msg("agent.model_menu.effort_persistent");
    case "ultrathink":
      return msg("agent.model_menu.effort_ultrathink");
    case "ultra":
      return msg("agent.model_menu.effort_ultra");
    // A saved retired level runs at the top level, so it reads as Max.
    case "max":
    case "ultracode":
      return msg("agent.model_menu.effort_max");
    default:
      return level;
  }
}
