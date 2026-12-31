import * as React from "react";

/** The part of a tool call of a chat that tells about a device. */
export interface DeviceCall {
  tool: string;
  status: string;
  payload?: Record<string, unknown>;
}

const DEVICE_TOOL = /(?:^|[._])device_(open|screenshot|close)$/;
const DEVICE_COMMAND = /(?:^|[\s/;&|])agent-device\s/;

const text = (value: unknown): string => {
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value) ?? "";
  } catch {
    return "";
  }
};

const part = (call: DeviceCall, name: "arguments" | "result"): unknown => call.payload?.[name];

/** The id of the device that a call opened, or that it asked for. */
function openedId(call: DeviceCall): string | null {
  const result = text(part(call, "result")).replaceAll("\\", "");
  const id = /"device"\s*:\s*\{[^{}]*?"id"\s*:\s*"([^"]+)"/.exec(result)?.[1];
  const asked = (part(call, "arguments") as { deviceId?: unknown } | undefined)?.deviceId;
  return id ?? (typeof asked === "string" ? asked : null);
}

/**
 * The devices that the agent of a live turn uses now, from its own tool calls.
 *
 * A device is in use from `device_open` until `device_close`, or while a command that names it runs.
 */
export function devicesInUse(calls: readonly DeviceCall[]): string[] {
  const used = new Set<string>();
  const running = new Set<string>();
  for (const call of calls) {
    const kind = DEVICE_TOOL.exec(call.tool)?.[1];
    if (kind === "close" && call.status === "done") {
      const asked = (part(call, "arguments") as { deviceId?: unknown } | undefined)?.deviceId;
      if (typeof asked === "string") used.delete(asked);
      else used.clear();
    } else if (kind === "open" && call.status === "done") {
      const id = openedId(call);
      if (id) used.add(id);
    } else if (call.status === "running") {
      const command = (part(call, "arguments") as { command?: unknown } | undefined)?.command;
      const line = text(command);
      if (DEVICE_COMMAND.test(line)) {
        const id = /(?:--udid|--serial)[= ]+["']?([\w.:@-]+)/.exec(line)?.[1];
        if (id) running.add(id);
      }
    }
  }
  return [...new Set([...used, ...running])];
}

/** The last device that the agent of a live turn opened and did not close. */
export function lastOpened(calls: readonly DeviceCall[]): string | null {
  const used = new Set(devicesInUse(calls));
  const open = calls.findLast((call) => call.status === "done" && DEVICE_TOOL.exec(call.tool)?.[1] === "open");
  const id = open ? openedId(open) : null;
  return id !== null && used.has(id) ? id : null;
}

const NONE: readonly string[] = [];
let inUse = new Map<string, readonly string[]>();
const listeners = new Set<() => void>();
const changed = () => listeners.forEach((listener) => listener());
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

function publish(chatId: string, ids: readonly string[]): void {
  const old = inUse.get(chatId) ?? NONE;
  if (old.join("\n") === ids.join("\n")) return;
  inUse = new Map(inUse);
  if (ids.length === 0) inUse.delete(chatId);
  else inUse.set(chatId, ids);
  changed();
}

/** Tells the device views which devices the agent of this chat uses. `calls` are those of the last turn. Gives the device it opened last. */
export function useAgentDevices(
  chatId: string | null,
  live: boolean,
  calls: readonly DeviceCall[] | undefined,
): string | null {
  const ids = React.useMemo(() => (live && calls ? devicesInUse(calls) : NONE), [live, calls]);
  React.useEffect(() => {
    if (chatId === null) return;
    publish(chatId, ids);
  }, [chatId, ids]);
  React.useEffect(() => {
    if (chatId === null) return;
    return () => publish(chatId, NONE);
  }, [chatId]);
  return React.useMemo(() => (live && calls ? lastOpened(calls) : null), [live, calls]);
}

/** True while an agent of any chat uses this device. The id can start with the name of its source. */
export function useAgentDrives(deviceId: string | null): boolean {
  const read = () => {
    if (deviceId === null) return false;
    const own = deviceId.slice(deviceId.indexOf("/") + 1);
    return [...inUse.values()].some((ids) => ids.some((id) => id === deviceId || id === own));
  };
  return React.useSyncExternalStore(subscribe, read, () => false);
}
