import type { DeviceScene, ScreenPlace } from "./device-scene";

/** The calls on the scene that the last test opened. */
export const sceneCalls: Array<[keyof DeviceScene, ...unknown[]]> = [];

/** What the next pointer hits. */
export const sceneHit: { place: ScreenPlace | null } = { place: null };

/** Stands in for the 3D scene in the tests. */
export function createDeviceScene(): DeviceScene {
  const tell =
    (name: keyof DeviceScene) =>
    (...args: unknown[]) =>
      void sceneCalls.push([name, ...args]);
  return {
    setRatio: tell("setRatio"),
    setAngle: tell("setAngle"),
    setKeyboard: tell("setKeyboard"),
    resize: tell("resize"),
    turn: tell("turn"),
    zoom: tell("zoom"),
    restore: tell("restore"),
    hit: () => sceneHit.place,
    close: tell("close"),
  };
}
