import { ApiError, isStorageQuotaError } from "@/shared/lib/api";
import { userErrorMessage } from "@/shared/lib/user-error";

// A failed import with one of these codes needs a new link, not a retry.
export const RECONNECT_CODES = new Set([
  "connectors.expired",
  "connectors.hf_expired",
  "connectors.reconnect_required",
]);

/** An import failure shown in the dialog: its text, and whether a new link fixes it. */
export interface ImportFailure {
  message: string;
  reconnect: boolean;
}

/**
 * Turn a failed import into the error the dialog shows.
 *
 * Args:
 *   err: The caught error.
 *   fallback: The text when the error has no user-facing message.
 *
 * Returns:
 *   The failure, or null for a storage-quota error (its own notice shows it).
 */
export function importFailure(err: unknown, fallback: string): ImportFailure | null {
  if (isStorageQuotaError(err)) return null;
  return {
    message: userErrorMessage(err, fallback),
    reconnect: err instanceof ApiError && !!err.code && RECONNECT_CODES.has(err.code),
  };
}
