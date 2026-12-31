import type { DeviceScene } from "./device-scene";

/** The calls on the scene that the last test opened. */
export const sceneCalls: Array<[keyof DeviceScene, ...unknown[]]> = [];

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
    restore: tell("restore"),
    hit: () => null,
    close: tell("close"),
  };
}
