"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { LoadingState } from "@/shared/ui/loading-state";
import { NumberInput } from "@/shared/ui/number-input";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { BusyLabel } from "@/shared/ui/spinner";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { PairedFields } from "@/shared/ui/paired-may";

const MOST_KEPT = 10_000;

/** What holds for all workflows: the switch, and how many skipped runs stay. */
export function SettingsDialog({
  turnOff,
  onClose,
}: {
  /** Rejects when the engine did not turn them off. */
  turnOff: () => Promise<void>;
  onClose: () => void;
}) {
  const [asking, setAsking] = React.useState(false);
  const may = usePairedMay("POST /local/engine/v1/workflows/enabled");
  const [busy, setBusy] = React.useState(false);
  if (asking)
    return (
      <ConfirmDialog
        open
        onOpenChange={setAsking}
        title={msg("workflows.turn_off_ask")}
        description={msg("workflows.turn_off_more")}
        confirmLabel={msg("workflows.turn_off")}
        cancelLabel={msg("workflows.cancel")}
        pending={busy}
        onConfirm={() => {
          setBusy(true);
          void turnOff().then(onClose, () => {
            setBusy(false);
            toast.error(msg("workflows.turn_off_failed"));
          });
        }}
      />
    );
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogTitleRow title={msg("workflows.settings")} />
        <div>
          <PairedFields call="POST /local/engine/v1/workflows/skippedKept">
            <SkippedKept />
          </PairedFields>
          <SettingsRow
            label={msg("workflows.turn_off")}
            description={msg("workflows.turn_off_more")}
          >
            <Button type="button" variant="outline" size="sm" className="max-lg:min-h-11" disabled={!may} onClick={() => setAsking(true)}>
              {msg("workflows.turn_off")}
            </Button>
          </SettingsRow>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function SkippedKept() {
  const [kept, setKept] = React.useState<number | null>(null);
  const [draft, setDraft] = React.useState<number | "">("");
  const [state, setState] = React.useState<"loading" | "failed" | "idle" | "saving">("loading");
  const [turn, setTurn] = React.useState(0);
  React.useEffect(() => {
    let live = true;
    void engineCall<number>("workflows", "skippedKept").then(
      (count) => {
        if (!live) return;
        setKept(count);
        setDraft(count);
        setState("idle");
      },
      () => live && setState("failed"),
    );
    return () => {
      live = false;
    };
  }, [turn]);

  if (state === "failed")
    return (
      <InlineErrorRow
        message={msg("workflows.kept_failed")}
        action={
          <button
            type="button"
            className="shrink-0 cursor-pointer underline underline-offset-4 max-lg:min-h-11"
            onClick={() => {
              setState("loading");
              setTurn((last) => last + 1);
            }}
          >
            {msg("workflows.retry")}
          </button>
        }
      />
    );
  const save = async () => {
    if (draft === "") return;
    setState("saving");
    try {
      const count = await engineCall<number>("workflows", "skippedKept", draft);
      setKept(count);
      setDraft(count);
    } catch {
      toast.error(msg("workflows.kept_not_saved"));
    }
    setState("idle");
  };
  return (
    <SettingsRow label={msg("workflows.kept")} description={msg("workflows.kept_more")}>
      {state === "loading" ? (
        <LoadingState name="workflow-settings" skeleton={<Bone className="h-9 w-32" />} />
      ) : (
        <>
          <NumberInput
            value={draft}
            onChange={setDraft}
            onClear={() => setDraft("")}
            min={0}
            max={MOST_KEPT}
            size="sm"
            disabled={state === "saving"}
            aria-label={msg("workflows.kept")}
          />
          <Button
            type="button"
            size="sm"
            className="max-lg:min-h-11"
            disabled={draft === "" || draft === kept || state === "saving"}
            onClick={() => void save()}
          >
            <BusyLabel name="workflow-kept" busy={state === "saving"}>
              {msg("workflows.save")}
            </BusyLabel>
          </Button>
        </>
      )}
    </SettingsRow>
  );
}
