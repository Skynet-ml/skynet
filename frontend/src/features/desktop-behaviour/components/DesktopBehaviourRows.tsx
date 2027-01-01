"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { msg } from "@/shared/lib/messages";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { behaviourBridge, readBehaviour } from "../bridge";
import type { DesktopSettings } from "../types";
import { DesktopRows } from "./DesktopRows";

/** The rows with the installed app's saved choices. Nothing on the web and in remote mode. */
export function DesktopBehaviourRows() {
  const [settings, setSettings] = React.useState<DesktopSettings | null>(null);
  const [failed, setFailed] = React.useState(false);
  const load = React.useCallback(() => {
    if (!behaviourBridge()) return;
    readBehaviour().then(
      (saved) => {
        setSettings(saved);
        setFailed(false);
      },
      () => setFailed(true),
    );
  }, []);
  React.useEffect(load, [load]);

  const bridge = behaviourBridge();
  if (!bridge) return null;
  if (failed)
    return (
      <InlineErrorRow
        className="my-3"
        message={msg("cli_settings.load_failed")}
        action={
          <Button size="sm" variant="ghost" onClick={load}>
            {msg("settings.model_privacy.retry")}
          </Button>
        }
      />
    );
  const change = (patch: Partial<DesktopSettings>) => {
    setSettings((shown) => shown && { ...shown, ...patch });
    bridge.save(patch).catch(() => {
      toast.error(msg("settings.upkeep.save_failed"));
      // The app still has the old choice.
      load();
    });
  };
  return <DesktopRows settings={settings} onChange={change} />;
}
