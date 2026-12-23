import type { ModelTag } from "@/shared/ui/agent/types";

const isPlace = (place: unknown): place is [number, number] =>
  Array.isArray(place) && place.length === 2 && place.every((n) => Number.isInteger(n) && n >= 0);

/** Read the models a stored user turn tags; an entry without an id or a name is dropped. */
export function parseStoredModelTags(raw: unknown): ModelTag[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  const tags = raw.flatMap((entry): ModelTag[] => {
    if (!entry || typeof entry !== "object") return [];
    const { value, label, effort, at } = entry as Record<string, unknown>;
    if (typeof value !== "string" || !value || typeof label !== "string" || !label) return [];
    const places = Array.isArray(at) ? at.filter(isPlace) : [];
    return [
      {
        value,
        label,
        ...(typeof effort === "string" && effort ? { effort } : {}),
        ...(places.length ? { at: places } : {}),
      },
    ];
  });
  return tags.length ? tags : undefined;
}
