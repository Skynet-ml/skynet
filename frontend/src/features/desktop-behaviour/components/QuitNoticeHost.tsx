"use client";

import * as React from "react";

import { isMac } from "@/shared/hooks/use-is-mac";
import { behaviourBridge, type QuitHint } from "../bridge";
import { QuitNotice } from "./QuitNotice";

/** A short press leaves no time to read, so the hold hint stays this long after the key is up. */
const HOLD_LINGER_MS = 1200;

/** Shows the quit hint while the desktop app says that the quit keys are down. */
export function QuitNoticeHost() {
  const [hint, setHint] = React.useState<{
    open: boolean;
    mode: Extract<QuitHint, { state: "down" }>["mode"];
  }>({ open: false, mode: "hold" });
  React.useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let mode: typeof hint.mode = "hold";
    const stop = behaviourBridge()?.onQuitHint((next) => {
      clearTimeout(timer);
      if (next.state === "down") {
        mode = next.mode;
        setHint({ open: true, mode });
        return;
      }
      const hide = () => setHint((shown) => ({ ...shown, open: false }));
      if (mode === "hold") timer = setTimeout(hide, HOLD_LINGER_MS);
      else hide();
    });
    return () => {
      clearTimeout(timer);
      stop?.();
    };
  }, []);
  return <QuitNotice {...hint} shortcut={isMac() ? "⌘Q" : "Ctrl+Q"} />;
}
