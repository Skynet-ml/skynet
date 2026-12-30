export type DevicePlatform = "ios" | "android";

export type DeviceState = "off" | "starting" | "on" | "lost";

export interface Device {
  id: string;
  name: string;
  /** Such as "iOS 26.2". */
  version: string;
  platform: DevicePlatform;
  /** A real phone on a cable or the network. The app cannot start it or turn it off. */
  physical: boolean;
  state: DeviceState;
}

/** What a platform still needs on this computer before it has devices. */
export type DeviceGap = "xcode" | "ios_runtime" | "android_sdk" | "android_device";

export interface PlatformStatus {
  platform: DevicePlatform;
  gap: DeviceGap | null;
}

export type DevicesLoad = "loading" | "failed" | "ready";

/** The buttons of the device itself. Android has all three, an iPhone has only home. */
export type DeviceButton = "home" | "back" | "recents";

export interface DeviceActions {
  start: (id: string) => void;
  stop: (id: string) => void;
  /** Look for devices and tools again. */
  refresh: () => void;
}
