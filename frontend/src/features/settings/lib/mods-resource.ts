import { prefetchResource } from "@/shared/hooks/use-cached-resource";
import { listMods } from "@/shared/lib/api";

export const MODS_KEY = "settings:mods";

/** Start the mods read before the tab opens, so the tab shows them at once. */
export function prefetchMods(): void {
  void prefetchResource(MODS_KEY, listMods).catch(() => undefined);
}

/** Read the mods again after the assistant changed one, so an open tab shows it. */
export function reloadMods(): void {
  void prefetchResource(MODS_KEY, listMods, true).catch(() => undefined);
}
