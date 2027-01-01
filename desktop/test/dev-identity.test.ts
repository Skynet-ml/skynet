import { afterEach, describe, expect, it } from "vitest";
import { appScheme, useAppScheme } from "../src/main/app-url";
import { devIdentity } from "../src/main/dev-identity";
import { allocatePorts, ownRange, POSTGRES_PORT_RANGE, usePortBase } from "../src/main/ports";
import { pgContainer, pgVolume, usePostgresNames } from "../src/main/postgres";

afterEach(() => {
  usePortBase(null);
  usePostgresNames(false);
  useAppScheme(null);
});

describe("devIdentity", () => {
  it("is off by default and in a packaged app", () => {
    expect(devIdentity({}, false)).toBeNull();
    expect(devIdentity({ SKYNET_DESKTOP_DEV_NAME: "two" }, true)).toBeNull();
  });

  it("gives a name and a port base", () => {
    expect(devIdentity({ SKYNET_DESKTOP_DEV_NAME: "two" }, false)).toEqual({ name: "two", appName: "Skynet two", portBase: 48200 });
    expect(devIdentity({ SKYNET_DESKTOP_DEV_NAME: "two", SKYNET_DESKTOP_PORT_BASE: "49000" }, false)?.portBase).toBe(49000);
  });

  it.each(["Two", "../x", "a b", "staging", "averylongname1"])("refuses the name %s", (name) => {
    expect(() => devIdentity({ SKYNET_DESKTOP_DEV_NAME: name }, false)).toThrow(/DEV_NAME/);
  });

  it.each(["48100", "48050", "48156", "80", "x"])("refuses the port base %s", (base) => {
    expect(() => devIdentity({ SKYNET_DESKTOP_DEV_NAME: "two", SKYNET_DESKTOP_PORT_BASE: base }, false)).toThrow(/PORT_BASE/);
  });
});

it("moves the ports, the Postgres names and the link scheme away from the normal app", async () => {
  const normal = { container: pgContainer(), volume: pgVolume({}) };
  usePortBase(48200);
  usePostgresNames(false, "two");
  useAppScheme(null, "two");
  expect(await allocatePorts(async () => true)).toEqual({ api: 48200, frontend: 48220 });
  expect(ownRange(POSTGRES_PORT_RANGE)).toEqual({ start: 48240, end: 48256 });
  expect(pgContainer()).toBe(`${normal.container}-two`);
  expect(pgVolume({})).not.toBe(normal.volume);
  expect(appScheme()).toBe("skynet-two");
});
