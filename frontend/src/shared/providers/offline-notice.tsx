"use client";

/** Show one warning toast while the browser has no network, like Claude Code. */

import { useEffect } from "react";
import { toast } from "react-toastify";
import { msg } from "@/shared/lib/messages";

const OFFLINE_TOAST_ID = "app-offline";

/** Show the offline toast; the fixed id keeps a second event from stacking a duplicate. */
function showOffline(): void {
  toast.warning(msg("app.offline"), {
    toastId: OFFLINE_TOAST_ID,
    autoClose: false,
    closeOnClick: false,
    draggable: false,
  });
}

/**
 * Watch the browser's online state and keep the offline toast in sync with it.
 *
 * Returns:
 *   Nothing: the toast container renders the notice.
 */
export function OfflineNotice() {
  useEffect(() => {
    const hide = () => toast.dismiss(OFFLINE_TOAST_ID);
    if (!navigator.onLine) showOffline();
    window.addEventListener("offline", showOffline);
    window.addEventListener("online", hide);
    return () => {
      window.removeEventListener("offline", showOffline);
      window.removeEventListener("online", hide);
    };
  }, []);
  return null;
}
