"use server";

/**
 * Server action that sends the legal strings to the in-app legal popup.
 *
 * The page catalog leaves these keys out to keep every page small (SKY-639),
 * so the popup asks for them only when the user opens it.
 */

import { SERVER_ONLY_KEY_PREFIXES, type UiCatalog } from "@/shared/lib/runtime-messages";
import { resolveActiveCatalog } from "./request-locale";

/** Return the legal keys of the request locale's catalog. */
export async function loadLegalMessages(): Promise<UiCatalog> {
  const catalog = await resolveActiveCatalog();
  return Object.fromEntries(
    Object.entries(catalog).filter(([key]) => SERVER_ONLY_KEY_PREFIXES.some((prefix) => key.startsWith(prefix))),
  );
}
