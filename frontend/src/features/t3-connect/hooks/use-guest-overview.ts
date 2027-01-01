import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import type { GuestLinkOverview } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";

const TOAST = { toastId: "guest-links" };

export interface GuestOverview {
  overview: GuestLinkOverview | null;
  failed: boolean;
  retry: () => void;
  changing: boolean;
  setEnabled: (enabled: boolean) => Promise<boolean>;
  close: (chatId: string, linkId: string) => Promise<boolean>;
}

/** Every guest link of this computer. The engine tells no changes of the list, so it is read again after each one. */
export function useGuestOverview(): GuestOverview {
  const [overview, setOverview] = React.useState<GuestLinkOverview | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [changing, setChanging] = React.useState(false);
  const newest = React.useRef(0);

  const read = React.useCallback(async () => {
    const mine = ++newest.current;
    try {
      const next = await engineCall<GuestLinkOverview>("guestLinks", "overview");
      if (mine !== newest.current) return;
      setOverview(next);
      setFailed(false);
    } catch {
      if (mine === newest.current) setFailed(true);
    }
  }, []);

  React.useEffect(() => {
    void read();
    return () => void (newest.current += 1);
  }, [read]);

  const change = async (method: string, ...args: unknown[]): Promise<boolean> => {
    setChanging(true);
    try {
      await engineCall<void>("guestLinks", method, ...args);
      return true;
    } catch {
      toast.error(msg("guest_link.error.change"), TOAST);
      return false;
    } finally {
      await read();
      setChanging(false);
    }
  };

  return {
    overview,
    failed,
    retry: () => {
      setFailed(false);
      void read();
    },
    changing,
    setEnabled: (enabled) => change("setEnabled", enabled),
    close: (chatId, linkId) => change("close", chatId, linkId),
  };
}
