"use client";

import * as React from "react";

import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";

import { createAnnouncer, type Announcer } from "../lib/announcer";
import type { ChatMoment } from "../lib/chat-moment";

/** Long enough for each reader to take the text, short enough that no one finds old text later. */
const CLEAR_MS = 7000;

function statusText(state: ChatMoment["state"]): string | null {
  switch (state) {
    case "idle":
      return null;
    case "working":
      return msg("sidebar.chats.status_working");
    case "approval":
      return msg("accessibility.say.approval");
    case "input":
      return msg("accessibility.say.input");
    case "done":
      return msg("accessibility.say.done");
    case "failed":
      return msg("accessibility.say.failed");
    case "stopped":
      return msg("accessibility.say.stopped");
  }
}

/**
 * Tells a screen reader what the open chat does. `moment` is null while the chat loads.
 *
 * The region is always on the page, because a reader does not hear a region that arrives with its
 * text. The text goes in past React, so a chat that streams does not render for it.
 */
export function ChatAnnouncer({ moment }: { moment: ChatMoment | null }) {
  const { announcements } = useDevicePrefs();
  const region = React.useRef<HTMLDivElement>(null);
  const announcer = React.useRef<Announcer | null>(null);

  React.useEffect(() => {
    let clear: ReturnType<typeof setTimeout> | undefined;
    const say = (text: string) => {
      const node = region.current;
      if (!node) return;
      clearTimeout(clear);
      // A reader stays silent when the text does not change, so a repeat gets a space that no one hears.
      node.textContent = node.textContent === text ? `${text}\u00A0` : text;
      clear = setTimeout(() => {
        node.textContent = "";
      }, CLEAR_MS);
    };
    const made = createAnnouncer(say, {
      status: statusText,
      thinking: () => msg("shared.agent.thinking"),
      more: () => msg("accessibility.say.more"),
    });
    announcer.current = made;
    return () => {
      clearTimeout(clear);
      made.dispose();
      announcer.current = null;
    };
  }, []);

  React.useEffect(() => {
    announcer.current?.update(moment, announcements);
  }, [moment, announcements]);

  return <div ref={region} aria-live="polite" className="sr-only" data-testid="chat-announcer" />;
}
