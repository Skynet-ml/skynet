import * as React from "react";
import { toast } from "react-toastify";

import { EngineError, engineCall, engineWatch } from "@/features/local-engine";
import type { GuestLinkState } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";

const TOAST = { toastId: "guest-link" };

const REFUSED = {
  disabled: "guest_link.off",
  connect_unavailable: "guest_link.error.connect",
  guest_text: "guest_link.error.text",
} as const;

/** The guest link of one chat, and its changes. The component that uses it has the chat as its key. */
export function useGuestLink(chatId: string) {
  const [state, setState] = React.useState<GuestLinkState | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);

  React.useEffect(
    () =>
      engineWatch<GuestLinkState>(
        "guestLinks",
        "watch",
        [chatId],
        (next) => {
          setState(next);
          setFailed(false);
        },
        ({ code, reason }) => {
          if (code === "disconnected" && reason !== "off" && reason !== "failed") return;
          setState(null);
          setFailed(true);
        },
      ),
    [chatId, attempt],
  );

  /** Gives null when the change did not work; the user then has the reason in a message. */
  const change = async <T>(method: string, ...args: unknown[]): Promise<{ value: T } | null> => {
    setBusy(true);
    try {
      return { value: await engineCall<T>("guestLinks", method, chatId, ...args) };
    } catch (error) {
      const reason = error instanceof EngineError ? error.reason : undefined;
      const known = reason && reason in REFUSED ? REFUSED[reason as keyof typeof REFUSED] : null;
      toast.error(msg(known ?? "guest_link.error.change"), TOAST);
      return null;
    } finally {
      setBusy(false);
    }
  };

  return {
    state,
    failed,
    retry: () => {
      setFailed(false);
      setAttempt((count) => count + 1);
    },
    busy,
    create: () => change<{ url: string }>("create"),
    close: (linkId: string) => change<void>("close", linkId),
    send: (messageId: string) => change<void>("send", messageId),
    dismiss: (messageId: string) => change<void>("dismiss", messageId),
  };
}
