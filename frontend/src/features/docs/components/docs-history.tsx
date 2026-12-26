"use client";

import * as React from "react";
import { usePathname, useRouter } from "next/navigation";

/**
 * Renders the page of an address that Next.js skips on Back and Forward.
 *
 * A click on an `#section` link adds a history entry with no router state, and
 * the router ignores such an entry. The address then changes, but the page of
 * the last address stays.
 */
export function DocsHistory() {
  const pathname = usePathname();
  const router = useRouter();
  React.useEffect(() => {
    const onPop = (event: PopStateEvent) => {
      const { pathname: target, search, hash } = window.location;
      if (event.state === null && target !== pathname) router.replace(target + search + hash);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, [pathname, router]);
  return null;
}
