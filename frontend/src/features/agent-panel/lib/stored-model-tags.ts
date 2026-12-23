import type { ModelTag } from "@/shared/ui/agent/types";

/** Read the models a stored user turn tags; an entry without an id or a name is dropped. */
export function parseStoredModelTags(raw: unknown): ModelTag[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  const tags = raw.flatMap((entry): ModelTag[] => {
    if (!entry || typeof entry !== "object") return [];
    const { value, label, effort } = entry as Record<string, unknown>;
    return typeof value === "string" && value && typeof label === "string" && label
      ? [{ value, label, ...(typeof effort === "string" && effort ? { effort } : {}) }]
      : [];
  });
  return tags.length ? tags : undefined;
}
