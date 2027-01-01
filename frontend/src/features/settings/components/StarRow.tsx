"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";
import { Star } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { BusyLabel } from "@/shared/ui/spinner";
import { PairedFields } from "@/shared/ui/paired-may";

const readStarred = () => engineCall<boolean>("sourceControl", "starred");

/** A GitHub star for Skynet, on a click only. It does not show when no GitHub login can give one. */
export function StarRow() {
  const { data } = useEngineRead(readStarred);
  const [given, setGiven] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  if (data === null) return null;
  const star = async () => {
    setBusy(true);
    try {
      if (!(await engineCall<boolean>("sourceControl", "star"))) throw new Error("not starred");
      setGiven(true);
    } catch {
      toast.error(msg("settings.star.failed"));
    }
    setBusy(false);
  };
  return (
    <PairedFields call="POST /local/engine/v1/sourceControl/star">
      <SettingsRow icon={Star} label={msg("settings.star.label")} description={msg("settings.star.hint")}>
        {data || given ? (
          <span role="status" className="text-sm text-muted-foreground">
            {msg("settings.star.done")}
          </span>
        ) : (
          <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => void star()}>
            <BusyLabel busy={busy} name="github-star">
              {msg("settings.star.give")}
            </BusyLabel>
          </Button>
        )}
      </SettingsRow>
    </PairedFields>
  );
}
