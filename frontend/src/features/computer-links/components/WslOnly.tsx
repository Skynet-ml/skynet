"use client";

import * as React from "react";
import { toast } from "react-toastify";

import type { WslDistro } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Desktop } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Switch } from "@/shared/ui/primitives/switch";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsRow } from "@/shared/ui/settings-row";

interface WslEngineState {
  wslOnly: boolean;
  /** Null for the default one. */
  distro: string | null;
  available: boolean;
  /** The policy of an organization, or one that cannot be read, keeps the engine in Windows. */
  managed: boolean;
  distros: readonly WslDistro[];
}
interface WslEngineBridge {
  state: () => Promise<WslEngineState | null>;
  /** Saves the choice and restarts the engine when it must run in another place. */
  set: (change: { wslOnly: boolean; distro?: string }) => Promise<WslEngineState | null>;
}
type Change = { to: "linux" | "windows" | "distro"; distro?: string };

/** Null on the web, in remote mode and in an older desktop app. */
function wslBridge(): WslEngineBridge | null {
  if (!isLocalMode()) return null;
  const { skynetDesktop } = window as { skynetDesktop?: { wslEngine?: WslEngineBridge } };
  return skynetDesktop?.wslEngine ?? null;
}

function Distros({
  distros,
  value,
  disabled,
  onChange,
}: {
  distros: readonly WslDistro[];
  value?: string;
  disabled?: boolean;
  onChange: (distro: string) => void;
}) {
  return (
    <Select value={value} disabled={disabled} onValueChange={onChange}>
      <SelectTrigger aria-label={msg("computer_links.wsl.distro")} className="w-full">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {distros.map(({ name, isDefault }) => (
          <SelectItem key={name} value={name}>
            <bdi>{isDefault ? msg("computer_links.wsl.distro.default", { name }) : name}</bdi>
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** Runs the engine only in Linux, and not in Windows. It shows nothing on a computer without WSL. */
export function WslOnly() {
  const [state, setState] = React.useState<WslEngineState | "failed" | null>(null);
  const [open, setOpen] = React.useState(false);
  // The dialog keeps its text while it closes.
  const [change, setChange] = React.useState<Change>({ to: "linux" });
  const [saving, setSaving] = React.useState(false);
  const load = React.useCallback(() => {
    void wslBridge()
      ?.state()
      .then(setState, () => setState("failed"));
  }, []);
  React.useEffect(load, [load]);

  if (state === "failed")
    return (
      <InlineErrorRow
        message={msg("computer_links.wsl.load_failed")}
        action={<RetryIconButton label={msg("notifications.retry")} onClick={load} />}
      />
    );
  if (!state || (!state.wslOnly && (!state.available || state.distros.length === 0))) return null;

  const { wslOnly, available, distros } = state;
  const current = state.distro ?? distros.find(({ isDefault }) => isDefault)?.name;
  const ask = (next: Change) => {
    setChange(next);
    setOpen(true);
  };
  const save = async () => {
    setSaving(true);
    try {
      const next = await wslBridge()?.set({
        wslOnly: change.to !== "windows",
        ...(change.distro && { distro: change.distro }),
      });
      if (!next) throw new Error("The app refused the change.");
      setState(next);
      setOpen(false);
    } catch {
      toast.error(msg("settings.upkeep.save_failed"));
    } finally {
      setSaving(false);
    }
  };
  return (
    <>
      <SettingsRow
        inline
        icon={Desktop}
        label={msg("computer_links.wsl_only.title")}
        description={msg(
          available
            ? "computer_links.wsl_only.hint"
            : state.managed
              ? "computer_links.wsl_only.managed"
              : "computer_links.wsl_only.unavailable",
        )}
      >
        {available ? (
          <Switch
            checked={wslOnly}
            disabled={saving}
            aria-label={msg("computer_links.wsl_only.title")}
            onCheckedChange={(on) => ask(on ? { to: "linux", distro: current } : { to: "windows" })}
          />
        ) : (
          <Button size="sm" variant="outline" onClick={() => ask({ to: "windows" })}>
            {msg("computer_links.wsl_only.windows")}
          </Button>
        )}
      </SettingsRow>
      {wslOnly && available && (
        <div className="ps-7 pb-2">
          <Distros
            distros={distros}
            value={current}
            disabled={saving}
            onChange={(distro) => distro !== current && ask({ to: "distro", distro })}
          />
        </div>
      )}
      <ConfirmDialog
        open={open}
        onOpenChange={(next) => !saving && setOpen(next)}
        title={msg(`computer_links.wsl_only.confirm.${change.to}`, { name: change.distro ?? "" })}
        description={msg("computer_links.wsl_only.confirm.restart")}
        confirmLabel={msg("computer_links.wsl_only.confirm.button")}
        cancelLabel={msg("computer_links.cancel")}
        confirmDisabled={change.to !== "windows" && !change.distro}
        pending={saving}
        pendingName="wsl-only"
        onConfirm={() => void save()}
      >
        {change.to === "linux" && (
          <Distros distros={distros} value={change.distro} onChange={(distro) => setChange({ to: "linux", distro })} />
        )}
        {change.to !== "windows" && (
          <ul className="flex list-disc flex-col gap-1 ps-4 text-xs text-muted-foreground">
            {(["install", "access", "chats"] as const).map((key) => (
              <li key={key}>{msg(`computer_links.wsl_only.consent.${key}`)}</li>
            ))}
          </ul>
        )}
      </ConfirmDialog>
    </>
  );
}
