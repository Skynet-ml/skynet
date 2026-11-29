/**
 * Pure rules for the caller's controls on items another user shared with them.
 */

import type { ShareRole } from "./api";

/** True when the caller may lower their own role to viewer (never raise it). */
export function canLowerToViewer(role: ShareRole | null | undefined): boolean {
  return role === "editor";
}
