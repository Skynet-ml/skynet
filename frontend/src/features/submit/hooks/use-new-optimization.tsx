"use client";

import type { ReactNode } from "react";
import { useRouter } from "next/navigation";

/**
 * Start a new optimization from any page. The setup no longer comes back from
 * the browser, so there is nothing to offer: /submit opens at once.
 *
 * Returns:
 *   `start`, to call in place of a plain link to /submit, and `dialog`, always null.
 */
export function useNewOptimization(): { start: () => void; dialog: ReactNode } {
  const router = useRouter();
  return { start: () => router.push("/submit"), dialog: null };
}
