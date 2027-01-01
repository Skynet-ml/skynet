import net from "node:net";
import { sessionBus, Variant, type Message, type MessageBus } from "dbus-next";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { askLinux, lowPowerReader } from "../src/main/low-power";

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

it("reads the mode of the Mac again only after 30 seconds", async () => {
  const ask = vi.fn(async () => "true\n");
  const read = lowPowerReader("darwin", ask);
  expect([await read(), await read()]).toEqual([true, true]);
  expect(ask).toHaveBeenCalledTimes(1);
  ask.mockResolvedValue("false\n");
  vi.advanceTimersByTime(30_000);
  expect(await read()).toBe(false);
});

it("does not guess the mode", async () => {
  expect(await lowPowerReader("darwin", async () => "")()).toBeNull();
  expect(await lowPowerReader("darwin", () => Promise.reject(new Error("down")))()).toBeNull();
  const ask = vi.fn(async () => "true");
  expect(await lowPowerReader("win32", ask)()).toBeNull();
  expect(ask).not.toHaveBeenCalled();
});

const modern = "org.freedesktop.UPower.PowerProfiles";
const legacy = "net.hadess.PowerProfiles";
const fakeBus = (profiles: Record<string, string>) => () =>
  ({
    on: () => undefined,
    disconnect: () => undefined,
    call: async ({ destination }: Message) => {
      const profile = profiles[destination ?? ""];
      if (!profile) throw new Error("service unavailable");
      return { body: [new Variant("s", profile)] };
    },
  }) as unknown as MessageBus;
const noFirmware = () => Promise.reject(new Error("no file"));

it("reads the mode of Linux from the power profile, then from the firmware", async () => {
  for (const [profiles, firmware, expected] of [
    [{ [modern]: "power-saver", [legacy]: "balanced" }, undefined, "true"],
    [{ [legacy]: "balanced" }, "low-power\n", "false"],
    [{}, "low-power\n", "true"],
    [{}, "quiet\n", "false"],
    [{}, undefined, ""],
  ] as const)
    expect(await askLinux(fakeBus(profiles), firmware === undefined ? noFirmware : async () => firmware)).toBe(expected);
  expect(await lowPowerReader("linux", () => askLinux(fakeBus({ [modern]: "power-saver" })))()).toBe(true);
  expect(await lowPowerReader("linux", () => askLinux(() => { throw new Error("no bus"); }, noFirmware))()).toBeNull();
});

async function listen(onPeer: (peer: net.Socket) => void) {
  const server = net.createServer(onPeer);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as net.AddressInfo;
  return { connect: () => sessionBus({ busAddress: `tcp:host=127.0.0.1,port=${port}` }), close: () => server.close() };
}

it("uses the firmware at once when the bus drops the connection", async () => {
  // The time does not move, so only the end of the connection can give the answer.
  const { connect, close } = await listen((peer) => peer.on("error", () => undefined).resume().end());
  expect(await askLinux(connect, async () => "low-power")).toBe("true");
  close();
});

it("gives up on a silent bus and closes the connection", async () => {
  vi.useRealTimers();
  const closed = Promise.withResolvers<void>();
  const { connect, close } = await listen((peer) => peer.on("error", () => undefined).resume().once("close", () => closed.resolve()));
  expect(await askLinux(connect, async () => "low-power")).toBe("true");
  await closed.promise;
  close();
});
