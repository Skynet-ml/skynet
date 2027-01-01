"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { useBroadcastOn } from "@/features/broadcast-mode";
import { useEngineOn } from "@/features/devices";
import type { JoinRequest } from "@/features/local-engine/types";
import { setDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";
import { Button } from "@/shared/ui/primitives/button";

import { useConnect } from "../hooks/use-connect";
import { JoinDialog } from "./JoinDialog";

/** As in T3: after the person puts one request off, no other notice comes for a day. */
const MUTE_MS = 24 * 3_600_000;
const CLOCK_MS = 15_000;

const mute = () => setDevicePrefs({ joinNoticesMutedUntil: Date.now() + MUTE_MS });

function Watching({ onNotSetUp }: { onNotSetUp: () => void }) {
  const connect = useConnect();
  const { joinNoticesMutedUntil: mutedUntil } = useDevicePrefs();
  // On a shared screen no account detail shows.
  const covered = useBroadcastOn();
  const [opened, setOpened] = React.useState<JoinRequest | null>(null);
  const [next, setNext] = React.useState<JoinRequest>();
  const { state } = connect;
  const notSetUp = state?.configured === false;
  React.useEffect(() => {
    if (notSetUp) onNotSetUp();
  }, [notSetUp, onNotSetUp]);

  const joining = state?.joining;
  React.useEffect(() => {
    const pick = () => {
      const now = Date.now();
      setNext(
        opened || covered || now < mutedUntil
          ? undefined
          : joining?.find(
              ({ waits, createdAt, expiresAt }) =>
                waits && Date.parse(expiresAt) > now && Date.parse(createdAt) > mutedUntil,
            ),
      );
    };
    pick();
    // A request ends, and the quiet day passes, with no news from the engine.
    const timer = setInterval(pick, CLOCK_MS);
    return () => clearInterval(timer);
  }, [joining, mutedUntil, opened, covered]);
  const latest = React.useRef(next);
  React.useEffect(() => {
    latest.current = next;
  });
  const id = next?.id;
  const name = next?.name;
  React.useEffect(() => {
    if (!id) return;
    // Only the person's own close is a "not now". A request that goes away is not.
    let byPerson = true;
    const review = () => {
      byPerson = false;
      if (latest.current) setOpened(latest.current);
    };
    // Each notice has its own id: the package ignores a new toast while one with the same id still fades out.
    const shown = toast.info(
      <span className="flex items-center gap-3">
        <span className="min-w-0 flex-1">
          <span className="block">{msg("t3_connect.join.title")}</span>
          <span dir="auto" className="block truncate text-xs">
            {msg("t3_connect.join.reported", { name: name ?? "" })}
          </span>
        </span>
        <Button size="sm" variant="outline" aria-haspopup="dialog" onClick={review}>
          {msg("t3_connect.join.review")}
        </Button>
      </span>,
      { autoClose: false, closeOnClick: false, onClose: () => byPerson && mute() },
    );
    return () => {
      byPerson = false;
      toast.dismiss(shown);
    };
  }, [id, name]);

  if (!opened || covered) return null;
  const close = () => setOpened(null);
  const putOff = () => {
    mute();
    close();
  };
  return (
    <JoinDialog
      opened={opened}
      now={joining?.find((request) => request.id === opened.id)}
      connect={connect}
      onDone={close}
      onClose={putOff}
    />
  );
}

/** Tells the person, on any page, that another computer asks to join their T3 Connect account. */
export function JoinNotice() {
  const on = useEngineOn();
  const { joinNotices } = useDevicePrefs();
  const [notSetUp, setNotSetUp] = React.useState(false);
  const stop = React.useCallback(() => setNotSetUp(true), []);
  return on && joinNotices && !notSetUp ? <Watching onNotSetUp={stop} /> : null;
}
