"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Cpu } from "@/shared/ui/icons";

import { PrefSwitch } from "./PrefRows";

interface EngineBridge {
  /** Null when this app has no engine. */
  get: () => Promise<boolean | null>;
  /** Restarts the app after a change. */
  set: (on: boolean) => Promise<unknown>;
}

/** Null on the web, on another device and in an older desktop app. */
function engineBridge(): EngineBridge | null {
  if (typeof window === "undefined" || !isLocalMode()) return null;
  return (window as { skynetDesktop?: { engine?: EngineBridge } }).skynetDesktop?.engine ?? null;
}

/** The switch for the chat engine of this computer. It shows how the app started, because a change needs a restart. */
export function LocalEngineRow() {
  const [on, setOn] = React.useState<boolean | null>(null);
  const [asking, setAsking] = React.useState(false);
  const [state, setState] = React.useState<"idle" | "restarting" | "failed">("idle");
  React.useEffect(() => {
    let gone = false;
    engineBridge()
      ?.get()
      .then((value) => !gone && setOn(value))
      // An app that does not answer has no switch to show.
      .catch(() => {});
    return () => {
      gone = true;
    };
  }, []);
  if (on === null) return null;
  const restart = async () => {
    setState("restarting");
    try {
      // The app closes this page, so the dialog waits until then.
      await engineBridge()?.set(!on);
    } catch {
      setState("failed");
    }
  };
  return (
    <>
      <PrefSwitch
        icon={Cpu}
        label={msg("settings.local_engine.label")}
        description={msg("settings.local_engine.description")}
        checked={on}
        onChange={() => {
          setState("idle");
          setAsking(true);
        }}
      />
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={msg(on ? "settings.local_engine.off_title" : "settings.local_engine.on_title")}
        description={msg(on ? "settings.local_engine.off_text" : "settings.local_engine.on_text")}
        confirmLabel={msg(on ? "settings.local_engine.off_confirm" : "settings.local_engine.on_confirm")}
        cancelLabel={msg("background_service.cancel")}
        onConfirm={() => void restart()}
        variant={on ? "danger" : "default"}
        pending={state === "restarting"}
        pendingName="local-engine-restart"
      >
        {state === "failed" && (
          <p role="alert" className="text-sm text-destructive">
            {msg("settings.local_engine.failed")}
          </p>
        )}
      </ConfirmDialog>
    </>
  );
}
