import type { ModelParts } from "@/shared/ui/agent/model-marks";
import type { ModelTag } from "@/shared/ui/agent/types";

/** Read the models a stored user turn tags; an entry without an id or a name is dropped. */
export function parseStoredModelTags(raw: unknown): ModelTag[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  const tags = raw.flatMap((entry): ModelTag[] => {
    if (!entry || typeof entry !== "object") return [];
    const { value, label } = entry as Record<string, unknown>;
    return typeof value === "string" && value && typeof label === "string" && label
      ? [{ value, label }]
      : [];
  });
  return tags.length ? tags : undefined;
}

/** Read the places in a stored user turn that the user did not write; a broken place is dropped. */
export function parseStoredModelParts(raw: unknown): ModelParts | undefined {
  if (!Array.isArray(raw)) return undefined;
  const parts = raw.filter(
    (part): part is [number, number] =>
      Array.isArray(part) && part.length === 2 && part.every((at) => Number.isInteger(at) && at >= 0),
  );
  return parts.length ? parts : undefined;
}
