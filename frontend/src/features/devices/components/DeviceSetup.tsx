"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { AgentRobot, ArrowsClockwise, HardDrive } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";
import { StatusPill } from "@/shared/ui/status-badge";
import { WizardStepper } from "@/shared/ui/wizard-stepper";

import { deviceActionFailed, type Devices } from "../hooks/use-devices";
import { PlatformRows } from "./PlatformRows";

/** The first setup of the devices: the support, what this computer has, and the agents. */
export function DeviceSetup({
  open,
  onOpenChange,
  devices,
  onSources,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  devices: Devices;
  /** Opens the settings, where the user adds a device of another place. */
  onSources: () => void;
}) {
  const [step, setStep] = React.useState(0);
  const [saving, setSaving] = React.useState(false);
  const { enabled, load, hosts, platforms, agentsAllowed, allowAgents, actions, setUp, turnOff } = devices;
  const mayRefresh = usePairedMay("POST /local/engine/v1/devices/refresh");
  const ready = enabled && (load === "ready" || hosts.some((host) => host.status === "ready"));
  const steps = [
    { id: "support", label: msg("devices.setup_support") },
    { id: "simulators", label: msg("devices.setup_simulators") },
    { id: "agents", label: msg("devices.setup_agents") },
  ];
  // The support can stop while a later step is open.
  const shown = ready ? step : 0;
  const close = (next: boolean) => {
    if (!next) setStep(0);
    onOpenChange(next);
  };
  const finish = async () => {
    setSaving(true);
    try {
      await engineCall<void>("deviceHosts", "finishSetUp");
      close(false);
    } catch {
      deviceActionFailed();
    } finally {
      setSaving(false);
    }
  };
  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent>
        <DialogTitleRow title={msg("devices.set_up_title")} description={msg("devices.set_up_hint")} />
        <WizardStepper
          steps={steps}
          step={shown}
          maxReachableStep={ready ? steps.length - 1 : 0}
          validateStep={() => ready}
          onSelect={setStep}
          locked={saving}
        />
        <div className="flex min-h-40 flex-col">
          {shown === 0 && (
            <>
              <SettingsRow
                icon={HardDrive}
                label={msg("devices.support")}
                description={msg("devices.support_hint")}
                inline
              >
                <Switch
                  checked={enabled || load === "loading"}
                  disabled={load === "loading"}
                  onCheckedChange={(on) => void (on ? setUp() : turnOff())}
                  aria-label={msg("devices.support")}
                />
              </SettingsRow>
              {load === "loading" && (
                <p role="status" className="py-2 text-xs text-muted-foreground">
                  {msg("devices.support_starting")}
                </p>
              )}
              {load === "failed" && (
                <InlineErrorRow
                  title={msg("devices.failed")}
                  message={msg("devices.failed_hint")}
                  action={
                    <Button variant="outline" size="xs" onClick={actions.refresh}>
                      {msg("devices.retry")}
                    </Button>
                  }
                />
              )}
            </>
          )}
          {shown === 1 && (
            <>
              <PlatformRows platforms={platforms} />
              <div className="flex flex-wrap gap-2 pt-3">
                <Button variant="outline" size="sm" onClick={actions.refresh} disabled={load === "loading" || (load === "ready" && !mayRefresh)}>
                  <ArrowsClockwise aria-hidden="true" />
                  {msg("devices.check_again")}
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    close(false);
                    onSources();
                  }}
                >
                  {msg("devices.add_source")}
                </Button>
              </div>
            </>
          )}
          {shown === 2 && (
            <SettingsRow
              icon={AgentRobot}
              label={msg("devices.agents")}
              description={msg("devices.agents_hint")}
              inline
            >
              <Switch checked={agentsAllowed} onCheckedChange={allowAgents} aria-label={msg("devices.agents")} />
            </SettingsRow>
          )}
        </div>
        <DialogFooter>
          <Button variant="outline" disabled={saving} onClick={() => (shown === 0 ? close(false) : setStep(shown - 1))}>
            {msg(shown === 0 ? "settings.keys.cancel" : "devices.setup_back")}
          </Button>
          <Button
            disabled={!ready || saving}
            onClick={() => (shown === steps.length - 1 ? void finish() : setStep(shown + 1))}
          >
            {msg(shown === steps.length - 1 ? "devices.setup_done" : "devices.setup_next")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
