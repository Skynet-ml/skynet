/** The devices adapter against a fake device hub: no simulator, no `adb`, no `xcrun`. The last test asks the real T3 server, with support off. */
import assert from "node:assert/strict";
import { globSync, mkdtempSync, rmSync } from "node:fs";
import { createServer, type IncomingMessage } from "node:http";
import type { AddressInfo } from "node:net";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, beforeEach, describe, test } from "node:test";
import { createDevices, devicesState, iosKey, rawPoint } from "../src/devices.ts";
import { openLocalChat, type LocalChat } from "../src/index.ts";
import type { DeviceScreenEvent, DevicesState } from "../src/types.ts";
import { startTestSidecar, t3Dir } from "./harness.ts";

const SPS = Buffer.from([0, 0, 0, 1, 0x67, 0x42, 0xc0, 0x1f, 0xaa]);
const KEY_FRAME = Buffer.concat([SPS, Buffer.from([0, 0, 0, 1, 0x65, 0x88, 0x80])]);
const PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==", "base64");

const chunk = (tag: number, payload: Buffer) => {
  const head = Buffer.alloc(5);
  head.writeUInt32BE(payload.length + 1);
  head[4] = tag;
  return Buffer.concat([head, payload]);
};
const tagged = (tag: number, value: object) => Buffer.concat([Buffer.from([tag]), Buffer.from(JSON.stringify(value))]);
async function until(check: () => boolean, what: string) {
  for (let tries = 0; !check(); tries++) {
    if (tries > 400) assert.fail(`never: ${what}`);
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
}

const state = (patch: object = {}) => ({
  hostStatus: "ready", hostStatuses: { local: { status: "ready" } }, sessions: [], agentAccessEnabled: false, onboardingCompleted: false, hubBasePath: "/x", revision: 1,
  hosts: [{ id: "local", label: "This computer", kind: "local", platforms: [{ platform: "ios", available: true }, { platform: "android", available: false, reason: "no sdk" }] }],
  devices: [
    { hostId: "local", id: "A", platform: "ios", name: "iPhone 17", version: "iOS 26.2", booted: true, physical: false },
    { hostId: "local", id: "B", platform: "ios", name: "iPad", version: "iOS 26.2", booted: false, physical: false },
    { hostId: "ssh-1", id: "C", platform: "ios", name: "Other", version: "iOS 26.2", booted: true, physical: false },
  ],
  bootingDevices: [{ hostId: "local", id: "B", platform: "ios", name: "iPad", version: "iOS 26.2", booted: false, physical: false, threadId: "t" }],
  ...patch,
}) as never;

describe("the state for the screens", () => {
  test("shows the devices of every host and what a platform of this computer misses", () => {
    const shown = devicesState(state());
    assert.deepEqual(shown.devices.map(({ id, host, state }) => [id, host, state]), [["A", "local", "on"], ["B", "local", "starting"], ["ssh-1/C", "ssh-1", "on"]]);
    assert.deepEqual(shown.hosts, [{ id: "local", name: "This computer", kind: "local", status: "ready", platforms: ["ios"] }]);
    assert.deepEqual(shown.platforms, [{ platform: "ios", gap: null }, { platform: "android", gap: "android_sdk" }]);
    assert.equal(shown.status, "ready");
  });

  test("tells a platform without devices from one that T3 still reads", () => {
    const hosts = [{ id: "local", platforms: [{ platform: "ios", available: true }, { platform: "android", available: true }] }];
    assert.deepEqual(devicesState(state({ hosts, devices: [] })).platforms.map((item) => item.gap), ["ios_runtime", "android_device"]);
    const hostStatuses = { local: { status: "ready", androidDiscoveryIncomplete: true } };
    assert.deepEqual(devicesState(state({ hosts, devices: [], hostStatuses })).platforms.map((item) => item.gap), ["ios_runtime", null]);
  });

  test("gives what a host said about a problem, also when the host is ready", () => {
    const [own] = devicesState(state({ hostStatuses: { local: { status: "ready", detail: "adb: no answer", incompletePlatforms: ["ios"], androidDiscoveryIncomplete: true } } })).hosts;
    assert.deepEqual([own!.status, own!.detail, own!.incomplete], ["ready", "adb: no answer", ["ios", "android"]]);
    const hosts = [{ id: "local", platforms: [] }, { id: "ssh-1", platforms: [] }];
    const failed = devicesState(state({ hosts, hostStatus: "failed", hostStatusDetail: "npm failed", hostStatuses: { local: { status: "failed" }, "ssh-1": { status: "failed" } } }));
    assert.deepEqual(failed.hosts.map((item) => item.detail), ["npm failed", undefined]);
    assert.deepEqual(devicesState(state({ hostStatus: "disabled", hostStatusDetail: "old" })).hosts.map((item) => item.detail), [undefined]);
  });

  test("claims nothing about the platforms while support is off", () => {
    const shown = devicesState(state({ hostStatus: "disabled", hostStatuses: {}, devices: [] }));
    assert.deepEqual([shown.enabled, shown.status, shown.platforms], [false, "off", []]);
  });
});

test("keys of a US keyboard, with Shift where the character needs it", () => {
  assert.deepEqual(iosKey("a"), { usage: 4, shift: false });
  assert.deepEqual(iosKey("Z"), { usage: 0x1d, shift: true });
  assert.deepEqual(iosKey("0"), { usage: 0x27, shift: false });
  assert.deepEqual(iosKey("@"), { usage: 0x1f, shift: true });
  assert.deepEqual(iosKey(" "), { usage: 0x2c, shift: false });
  assert.deepEqual(iosKey("?"), { usage: 0x38, shift: true });
  assert.equal(iosKey("\u05d0"), undefined);
});

test("a touch on a turned phone goes to its place on the picture that does not turn", () => {
  assert.deepEqual(rawPoint({ x: 0.25, y: 0 }, "landscape_left", true), { x: 0, y: 0.75 });
  assert.deepEqual(rawPoint({ x: 0.25, y: 0 }, "landscape_right", true), { x: 1, y: 0.25 });
  assert.deepEqual(rawPoint({ x: 0.25, y: 0 }, "landscape_left", false), { x: 0.25, y: 0 });
});

describe("the screen through a fake hub", () => {
  const server = createServer();
  const requests: IncomingMessage[] = [];
  const calls: [string, any][] = [];
  const got: any[] = [];
  let sockets: any[] = [];
  let sockServer: any;
  let avccStatus = 200;
  let picture = PNG;
  let devices: ReturnType<typeof createDevices>;
  let send: (state: never) => void = () => {};

  before(async () => {
    const [ws] = globSync(join(t3Dir, "node_modules/.pnpm/ws@8*/node_modules/ws/index.js"));
    const { WebSocketServer } = createRequire(import.meta.url)(ws!);
    sockServer = new WebSocketServer({ server });
    sockServer.on("connection", (socket: any, request: IncomingMessage) => {
      requests.push(request);
      sockets.push(socket);
      socket.on("message", (data: Buffer, binary: boolean) => got.push(binary ? [data[0], JSON.parse(data.toString("utf8", 1))] : JSON.parse(String(data))));
      if (request.url!.includes("serve-sim")) {
        socket.send(tagged(0x82, { width: 390, height: 844, orientation: "portrait" }));
        socket.send(Buffer.from([0x83]));
      } else {
        socket.send(JSON.stringify({ type: "video-session" }));
        socket.send(KEY_FRAME);
      }
    });
    server.on("request", (request, response) => {
      requests.push(request);
      if (request.url!.includes("stream.avcc")) {
        response.writeHead(avccStatus);
        if (avccStatus !== 200) return void response.end();
        const video = Buffer.concat([chunk(1, Buffer.from([1, 0x64, 0, 0x28, 9])), chunk(2, Buffer.from("key")), chunk(3, Buffer.from("delta"))]);
        // Cut in the middle of a frame, as a network does.
        response.write(video.subarray(0, 12));
        return void setTimeout(() => response.write(video.subarray(12)), 20);
      }
      response.end(request.url!.includes("screenshot") ? picture : "jpeg");
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    const connection = {
      http: { baseUrl: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, authorization: "Bearer secret" },
      call: async (method: string, input: any) => {
        calls.push([method, input]);
        return { deviceId: input.deviceId === "Pixel" ? "emulator-5554" : input.deviceId };
      },
      subscribe: (_method: string, _input: unknown, onValue: (state: never) => void) => {
        send = onValue;
        return () => {};
      },
    };
    devices = createDevices({ connection, shell: { ready: async () => {} } } as never);
  });
  beforeEach(() => { requests.length = calls.length = got.length = 0; sockets = []; avccStatus = 200; picture = PNG; });
  after(() => { sockServer.close(); server.closeAllConnections(); server.close(); });

  test("iOS: video, taps, swipes, text, buttons and rotation", async () => {
    const events: DeviceScreenEvent[] = [];
    const screen = await devices.openScreen({ chatId: "chat", deviceId: "A", platform: "ios" }, (event) => events.push(event));
    await until(() => events.some((event) => event.type === "input" && event.ready) && events.filter((event) => event.type === "frame").length === 2, "video and input");
    assert.deepEqual(calls, [["device.open", { threadId: "chat", hostId: "local", deviceId: "A", platform: "ios", boot: false }]]);
    assert.ok(requests.every((request) => request.headers.authorization === "Bearer secret" && request.url!.includes("hostId=local")));
    const config = events.find((event) => event.type === "config");
    assert.deepEqual(config, { type: "config", codec: "avc1.640028", description: Buffer.from([1, 0x64, 0, 0x28, 9]).toString("base64") });
    assert.deepEqual(events.flatMap((event) => (event.type === "frame" ? [[event.key, Buffer.from(event.data, "base64").toString()]] : [])), [[true, "key"], [false, "delta"]]);

    await screen.reply({ type: "touch", from: { x: 0.5, y: 0.5 }, to: { x: 0.5, y: 0.5 } });
    await screen.reply({ type: "key", key: "A" });
    await screen.reply({ type: "key", key: "Shift" });
    await screen.reply({ type: "button", button: "recents" });
    await screen.reply({ type: "rotate" });
    await screen.reply({ type: "touch", from: { x: 0.25, y: 0 }, to: { x: 0.75, y: 0 } });
    await until(() => got.length === 20, "20 messages");
    assert.deepEqual(got.slice(0, 8), [
      [3, { type: "begin", x: 0.5, y: 0.5 }], [3, { type: "end", x: 0.5, y: 0.5 }],
      [6, { type: "down", usage: 0xe1 }], [6, { type: "down", usage: 4 }], [6, { type: "up", usage: 4 }], [6, { type: "up", usage: 0xe1 }],
      [4, { button: "app_switcher" }], [7, { orientation: "landscape_left" }],
    ]);
    assert.deepEqual([got[8], got[19]], [[3, { type: "begin", x: 0, y: 0.75 }], [3, { type: "end", x: 0, y: 0.25 }]]);
    await assert.rejects(screen.reply({ type: "key", key: "\u05d0" }), { code: "unsupported", reason: "key" });
    await assert.rejects(async () => screen.reply({ type: "touch", from: { x: 2, y: 0 }, to: { x: 0, y: 0 } }), { code: "invalid" });
    const before = events.length;
    screen.detach();
    await until(() => sockets.every((socket) => socket.readyState === 3), "a closed input");
    assert.equal(events.length, before);
  });

  test("a simulator with a hinge folds, stands, and turns back from its stand", async () => {
    const events: any[] = [];
    const screen = await devices.openScreen({ deviceId: "A", platform: "ios" }, (event) => events.push(event));
    await until(() => events.some((event) => event.type === "input" && event.ready), "input");
    await assert.rejects(screen.reply({ type: "fold", position: "book" }), { code: "unsupported" });
    const socket = sockets.at(-1);
    const show = async (hinge: object) => {
      const before = events.length;
      socket.send(tagged(0x82, { width: 800, height: 700, orientation: "landscape_left", supportsHingeAngle: true, screenId: 0, ...hinge }));
      await until(() => events.length > before, "the new screen");
    };
    let answer: object = { ok: true };
    socket.on("message", (data: Buffer) => { if (data[0] === 0x10) socket.send(tagged(0x90, { requestId: JSON.parse(data.toString("utf8", 1)).requestId, ...answer })); });

    await show({ hingeAngle: 180, hingePose: "open" });
    assert.deepEqual(events.findLast((event) => event.type === "screen").hinge, { angle: 180, stand: null });
    await screen.reply({ type: "fold", position: "book" });
    await screen.reply({ type: "fold", position: "tent" });
    await show({ hingeAngle: 60, hingePose: "tent", orientation: "portrait" });
    assert.deepEqual(events.findLast((event) => event.type === "screen").hinge, { angle: 60, stand: "tent" });
    await screen.reply({ type: "fold", position: "open" });
    assert.deepEqual(got, [
      [0x10, { requestId: 1, command: { control: "angle", value: 90 } }],
      [0x10, { requestId: 2, command: { control: "pose", value: "tent" } }],
      [7, { orientation: "landscape_left" }],
      [0x10, { requestId: 3, command: { control: "angle", value: 180 } }],
    ]);
    answer = { ok: false, error: "no" };
    await assert.rejects(screen.reply({ type: "fold", position: "closed" }), { code: "refused" });
    await assert.rejects(async () => screen.reply({ type: "fold", position: "flat" as never }), { code: "invalid" });
    socket.removeAllListeners("message");
    const lost = assert.rejects(screen.reply({ type: "fold", position: "closed" }), { code: "disconnected" });
    await new Promise((resolve) => setTimeout(resolve, 20));
    screen.detach();
    await lost;
  });

  test("Android: one socket for video and input", async () => {
    const events: DeviceScreenEvent[] = [];
    const screen = await devices.openScreen({ chatId: "chat", deviceId: "emulator-5554", platform: "android" }, (event) => events.push(event));
    await until(() => events.some((event) => event.type === "frame"), "a frame");
    assert.deepEqual(events.map((event) => event.type), ["input", "config", "frame"]);
    assert.deepEqual(events[1], { type: "config", codec: "avc1.42c01f" });
    for (const key of ["\u05d0", "Enter", "Escape"]) await screen.reply({ type: "key", key });
    await screen.reply({ type: "button", button: "back" });
    await screen.reply({ type: "refresh" });
    await screen.reply({ type: "rotate" });
    await until(() => got.length === 5, "5 messages");
    assert.deepEqual(got, [{ type: "text", text: "\u05d0" }, { type: "key", keycode: 66 }, { type: "back" }, { type: "back" }, { type: "reset-video", ack: false }]);
    assert.deepEqual(calls.at(-1), ["device.action", { hostId: "local", deviceId: "emulator-5554", type: "setOrientation", value: "landscape_left" }]);
    screen.detach();
  });

  test("a screen that cannot stream, or that another program took, ends", async () => {
    avccStatus = 409;
    let events: string[] = [];
    await devices.openScreen({ deviceId: "A", platform: "ios" }, (event) => events.push(event.type));
    await until(() => events.at(-1) === "ended", "the end after 409");
    avccStatus = 200;
    events = [];
    sockets = [];
    await devices.openScreen({ deviceId: "A", platform: "ios" }, (event) => events.push(event.type));
    await until(() => sockets.length > 0 && events.includes("frame"), "an open input");
    sockets.at(-1).close(4001);
    await until(() => events.at(-1) === "ended", "the end after 4001");
  });

  test("stop closes the device of the chat that has it open, and only then", async () => {
    const stop = devices.watch(() => {}, assert.fail);
    send(state({ sessions: [{ threadId: "chat", hostId: "ssh-1", deviceId: "C", platform: "ios", openedAt: "" }] }));
    await devices.stop({ chatId: "chat", deviceId: "ssh-1/C", platform: "ios" });
    await devices.stop({ chatId: "other", deviceId: "ssh-1/C", platform: "ios" });
    await devices.stop({ chatId: "chat", deviceId: "A", platform: "ios" });
    send(state());
    await devices.stop({ chatId: "chat", deviceId: "ssh-1/C", platform: "ios" });
    stop();
    assert.deepEqual(calls[0], ["device.close", { threadId: "chat", hostId: "ssh-1", deviceId: "C", shutdown: true }]);
    assert.deepEqual(calls.slice(1).map(([method, input]) => [method, input.hostId, input.deviceId]), [
      ["device.shutdown", "ssh-1", "C"], ["device.shutdown", "local", "A"], ["device.shutdown", "ssh-1", "C"],
    ]);
  });

  test("the choice for the agents and a new look at this computer reach T3", async () => {
    calls.length = 0;
    await devices.setAgentsAllowed(true);
    await devices.setAgentsAllowed(false);
    await devices.refresh();
    assert.deepEqual(calls, [
      ["device.configure", { agentAccessEnabled: true }], ["device.configure", { agentAccessEnabled: false }], ["device.list", { retryHostId: "local" }],
    ]);
    calls.length = 0;
  });

  test("start, stop and picture", async () => {
    assert.deepEqual(await devices.start({ deviceId: "Pixel", platform: "android" }), { deviceId: "emulator-5554" });
    await devices.stop({ deviceId: "A", platform: "ios" });
    assert.deepEqual(await devices.start({ deviceId: "ssh-1/C", platform: "ios" }), { deviceId: "ssh-1/C" });
    assert.deepEqual([calls.at(-1)![1].hostId, calls.at(-1)![1].deviceId], ["ssh-1", "C"]);
    calls.pop();
    assert.deepEqual(calls.map(([method, input]) => [method, input.boot]), [["device.open", true], ["device.shutdown", undefined]]);
    assert.deepEqual(await devices.picture({ deviceId: "A", platform: "ios" }), { mimeType: "image/png", base64: PNG.toString("base64") });
    assert.deepEqual([requests[0]!.method, requests[0]!.url], ["POST", "/api/device-hub/vendor/serve-sim/api/screenshot?device=A&hostId=local"]);
    picture = Buffer.from("no picture");
    await assert.rejects(devices.picture({ deviceId: "A", platform: "ios" }), { code: "disconnected" });
    await assert.rejects(devices.start({ deviceId: "", platform: "ios" }), { code: "invalid" });
  });
});

/** Only the read: `setUp` would look for real simulators. */
test("the real T3 server says that support is off on a new computer", async () => {
  const { sidecar } = await startTestSidecar();
  let chat: LocalChat | undefined;
  try {
    chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
    const states: DevicesState[] = [];
    const stop = chat.devices.watch((value) => states.push(value), (error) => assert.fail(error));
    await until(() => states.length > 0, "a state");
    stop();
    const access = chat.devices;
    const folder = mkdtempSync(join(tmpdir(), "devices-"));
    assert.deepEqual(await access.setAgentAccess({ on: true, folder }), { on: false, folder: true });
    assert.deepEqual(await access.agentAccess(folder), { on: false, folder: true });
    assert.deepEqual(await access.setAgentAccess({ on: null, folder }), { on: false, folder: null });
    await assert.rejects(access.setAgentAccess({ on: null }), { code: "invalid" });
    rmSync(folder, { recursive: true, force: true });
    assert.deepEqual(states[0], { enabled: false, status: "off", devices: [], platforms: [], agentsAllowed: false, hosts: states[0]!.hosts, setUpDone: false, toolsUpdate: true });
  } finally {
    await chat?.close();
    await sidecar.stop();
  }
});
