import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, engineWatch } from "@/features/local-engine";
import type { DeviceHost, DevicesState, DeviceTarget } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";

import type { Device, DeviceActions, DevicesLoad, PlatformStatus } from "../types";

const TOAST = { toastId: "device-action" };

/** Tells the user that the last action did not work. */
export function deviceActionFailed(): void {
  toast.error(msg("devices.action_failed"), TOAST);
}

function without(ids: ReadonlySet<string>, id: string): ReadonlySet<string> {
  const next = new Set(ids);
  next.delete(id);
  return next;
}

export interface Devices {
  load: DevicesLoad;
  devices: Device[];
  platforms: PlatformStatus[];
  agentsAllowed: boolean;
  allowAgents: (allowed: boolean) => void;
  actions: DeviceActions;
  /** True when the user did not finish the setup, or turned the devices off. */
  needsSetUp: boolean;
  enabled: boolean;
  setUpDone: boolean;
  hosts: readonly DeviceHost[];
  /** The programs of the hosts can be updated. */
  toolsUpdate: boolean;
  /** Turns device support on. */
  setUp: () => Promise<void>;
  turnOff: () => Promise<void>;
  /** The screen of this device ended. */
  lose: (id: string) => void;
  target: (id: string) => DeviceTarget | null;
}

/**
 * Follows the phones and simulators of this computer.
 *
 * `onNewId` tells that a device got another id when it started, as an Android emulator does.
 */
export function useDevices({
  chatId,
  onNewId,
}: {
  chatId?: string;
  onNewId?: (id: string, newId: string) => void;
}): Devices {
  const [state, setState] = React.useState<DevicesState | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [setUpFailed, setSetUpFailed] = React.useState(false);
  const [settingUp, setSettingUp] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);
  const [starting, setStarting] = React.useState<ReadonlySet<string>>(new Set());
  const [lost, setLost] = React.useState<ReadonlySet<string>>(new Set());
  const [agentsWanted, setAgentsWanted] = React.useState<boolean | null>(null);
  const newId = React.useRef(onNewId);
  React.useEffect(() => {
    newId.current = onNewId;
  });

  React.useEffect(
    () =>
      engineWatch<DevicesState>(
        "devices",
        "watch",
        [],
        (next) => {
          setState(next);
          setFailed(false);
        },
        (error) => {
          if (error.reason === "starting") return;
          setState(null);
          setFailed(true);
        },
      ),
    [attempt],
  );

  const setUp = React.useCallback(async () => {
    setSettingUp(true);
    setSetUpFailed(false);
    try {
      await engineCall<void>("devices", "setUp");
    } catch {
      setSetUpFailed(true);
    } finally {
      setSettingUp(false);
    }
  }, []);

  const turnOff = async () => {
    try {
      await engineCall<void>("deviceHosts", "turnOff");
    } catch {
      deviceActionFailed();
    }
  };

  const target = (id: string): DeviceTarget | null => {
    const device = state?.devices.find((item) => item.id === id);
    if (!device) return null;
    return { deviceId: id, platform: device.platform, ...(chatId === undefined ? {} : { chatId }) };
  };

  const start = async (id: string) => {
    const place = target(id);
    if (!place || starting.has(id)) return;
    setStarting((ids) => new Set(ids).add(id));
    try {
      const { deviceId } = await engineCall<{ deviceId: string }>("devices", "start", place);
      setLost((ids) => without(ids, id));
      if (deviceId !== id) newId.current?.(id, deviceId);
    } catch {
      deviceActionFailed();
    } finally {
      setStarting((ids) => without(ids, id));
    }
  };

  const stop = async (id: string) => {
    const place = target(id);
    if (!place) return;
    try {
      await engineCall<void>("devices", "stop", place);
      setLost((ids) => without(ids, id));
    } catch {
      deviceActionFailed();
    }
  };

  const stopAll = async () => {
    try {
      const { failed: left } = await engineCall<{ failed: string[] }>("deviceHosts", "stopAll");
      if (left.length > 0) deviceActionFailed();
    } catch {
      deviceActionFailed();
    }
  };

  const refresh = async () => {
    if (state === null) {
      setFailed(false);
      setAttempt((count) => count + 1);
      return;
    }
    if (!state.enabled) return setUp();
    try {
      await engineCall<void>("devices", "refresh");
    } catch {
      deviceActionFailed();
    }
  };

  const allowAgents = async (allowed: boolean) => {
    setAgentsWanted(allowed);
    try {
      await engineCall<void>("devices", "setAgentsAllowed", allowed);
    } catch {
      deviceActionFailed();
    } finally {
      setAgentsWanted(null);
    }
  };

  const devices = (state?.devices ?? []).map(
    (device): Device => ({
      ...device,
      state: starting.has(device.id)
        ? "starting"
        : device.state === "on" && lost.has(device.id)
          ? "lost"
          : device.state,
    }),
  );
  const preparing = state?.status === "preparing" && devices.length === 0;
  const load: DevicesLoad =
    failed || setUpFailed || state?.status === "failed"
      ? "failed"
      : state === null || settingUp || preparing
        ? "loading"
        : state.enabled
          ? "ready"
          : "off";

  return {
    load,
    devices,
    platforms: (state?.platforms ?? []).map((platform) => ({ ...platform })),
    agentsAllowed: agentsWanted ?? state?.agentsAllowed ?? false,
    allowAgents: (allowed) => void allowAgents(allowed),
    actions: {
      start: (id) => void start(id),
      stop: (id) => void stop(id),
      stopAll: () => void stopAll(),
      refresh: () => void refresh(),
    },
    needsSetUp: state !== null && (!state.enabled || !state.setUpDone),
    enabled: state?.enabled ?? false,
    setUpDone: state?.setUpDone ?? false,
    hosts: state?.hosts ?? [],
    toolsUpdate: state?.toolsUpdate ?? false,
    setUp,
    turnOff,
    lose: React.useCallback((id: string) => setLost((ids) => new Set(ids).add(id)), []),
    target,
  };
}
