import * as React from "react";

/** The device that floats over a chat. Only one floats at a time. */
export interface FloatingPlace {
  chatId: string | null;
  deviceId: string;
}

let place: FloatingPlace | null = null;
const listeners = new Set<() => void>();
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

export function floatDevice(next: FloatingPlace | null): void {
  place = next;
  listeners.forEach((listener) => listener());
}

export function useFloatingPlace(): FloatingPlace | null {
  return React.useSyncExternalStore(
    subscribe,
    () => place,
    () => null,
  );
}

/** The devices on the screen of a Devices tab now. One of them does not float by itself. */
const shown = new Map<symbol, string>();

export function deviceIsShown(deviceId: string): boolean {
  // An agent names a device of another source without that source.
  return [...shown.values()].some((id) => id === deviceId || id.endsWith(`/${deviceId}`));
}

export function useShownDevice(deviceId: string | null): void {
  React.useEffect(() => {
    if (deviceId === null) return;
    const key = Symbol(deviceId);
    shown.set(key, deviceId);
    return () => void shown.delete(key);
  }, [deviceId]);
}
