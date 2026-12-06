"use client";

/**
 * A no-op root mount. The chat's setup now deletes its own server draft when
 * its run starts, so nothing listens here. The root layout still renders it.
 */
export function PreflightNotifications() {
  return null;
}
