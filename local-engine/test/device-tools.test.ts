/** The tools panel and the sources of devices, against a fake hub and a fake T3: no simulator, no `ssh`, no Expo. */
import assert from "node:assert/strict";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { after, before, beforeEach, describe, test } from "node:test";
import { createDeviceHosts } from "../src/device-hosts.ts";
import { androidElements, createDeviceTools, iosElements } from "../src/device-tools.ts";
import type { DeviceEvent } from "../src/types.ts";

const PHONE = { deviceId: "A", platform: "ios" } as const;
const FOLD = { deviceId: "mini/emulator-5554", platform: "android" } as const;

test("the elements of an iPhone, without the one that covers the screen", () => {
  const frame = (x: number, y: number, width: number, height: number) => ({ x, y, width, height });
  assert.deepEqual(iosElements([{ type: "Application", frame: frame(0, 0, 400, 800), children: [
    { AXLabel: "Buy", frame: frame(100, 200, 200, 80) },
    { AXLabel: "Off", frame: frame(500, 0, 10, 10) },
    { AXUniqueId: "cart", frame: frame(0, 0, 40, 80), children: null },
  ] }]), [{ label: "Buy", x: 0.25, y: 0.25, width: 0.5, height: 0.1 }, { label: "cart", x: 0, y: 0, width: 0.1, height: 0.1 }]);
  assert.deepEqual(iosElements(null), []);
});

test("the elements of an Android screen that a person can name or press", () => {
  const box = (left: number, top: number, right: number, bottom: number) => ({ left, top, right, bottom });
  assert.deepEqual(androidElements({ nodes: [
    { bounds: box(0, 0, 100, 200) },
    { bounds: box(0, 0, 50, 100), text: "Sign in" },
    { bounds: box(50, 0, 100, 100), className: "android.widget.Button", clickable: true },
    { bounds: box(0, 0, 10, 10), className: "android.view.View" },
  ] }), [{ label: "Sign in", x: 0, y: 0, width: 0.5, height: 0.5 }, { label: "Button", x: 0.5, y: 0, width: 0.5, height: 0.5 }]);
  assert.deepEqual(androidElements({}), []);
});

describe("the tools through a fake hub", () => {
  const requests: { method: string; url: string; body: string }[] = [];
  const calls: [string, any][] = [];
  const streams: ServerResponse[] = [];
  let posture = "opened";
  const server = createServer(async (request: IncomingMessage, response) => {
    let body = "";
    for await (const part of request) body += part;
    requests.push({ method: request.method!, url: request.url!, body });
    if (request.headers.accept === "text/event-stream") {
      streams.push(response);
      response.writeHead(200, { "content-type": "text/event-stream" });
      response.write(request.url!.includes("appstate")
        ? 'data: {"bundleId":"com.example.app"}\n\ndata: broken\n\ndata: null\n\n'
        : 'data: {"events":[{"id":1,"timestamp":"2026-12-30T10:11:12Z","summary":"Tap"}]}\n\ndata: {"event":{"id":2,"timestamp":"x","msg":"Lau');
      if (!request.url!.includes("appstate")) setTimeout(() => response.write('nch"}}\n\n'), 20);
      return;
    }
    if (request.method === "POST") posture = JSON.parse(body).posture;
    response.end(JSON.stringify(request.url!.includes("fold") ? { ok: true, fold: { supported: true, posture, hingeAngle: null } } : []));
  });
  let tools: ReturnType<typeof createDeviceTools>;
  before(async () => {
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    tools = createDeviceTools({ connection: {
      http: { baseUrl: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, authorization: "Bearer secret" },
      call: async (method: string, input: any) => {
        calls.push([method, input]);
        return { hostId: "local", deviceId: "A", readAt: "", foregroundApp: { id: "com.example.app" }, settings: { appearance: "dark", textSize: undefined, location: null } };
      },
    } } as never);
  });
  beforeEach(() => { requests.length = calls.length = 0; });
  after(() => { server.closeAllConnections(); server.close(); });

  test("reads the settings and changes one", async () => {
    const shown = { settings: { appearance: "dark" }, foregroundApp: { appId: "com.example.app" } };
    assert.deepEqual(await tools.detail(PHONE), shown);
    assert.deepEqual(await tools.act(FOLD, { type: "setAppearance", value: "dark" }), shown);
    assert.deepEqual(calls, [
      ["device.detail", { hostId: "local", deviceId: "A" }],
      ["device.action", { type: "setAppearance", value: "dark", hostId: "mini", deviceId: "emulator-5554" }],
    ]);
  });

  test("folds a phone of another host", async () => {
    assert.deepEqual(await tools.fold(FOLD), { closed: false, angle: null });
    assert.deepEqual(await tools.setFold(FOLD, true), { closed: true, angle: null });
    assert.deepEqual(requests.map(({ method, url, body }) => [method, url, body]), [
      ["GET", "/api/device-hub/vendor/serve-emu/api/fold?device=emulator-5554&hostId=mini", ""],
      ["POST", "/api/device-hub/vendor/serve-emu/api/fold?device=emulator-5554&hostId=mini", '{"posture":"closed"}'],
    ]);
    assert.equal(await tools.fold(PHONE), null);
  });

  test("tells the app in front and the events, until the reader leaves", async () => {
    const events: DeviceEvent[] = [];
    const session = await tools.openEvents(PHONE, (event) => events.push(event));
    for (let tries = 0; events.length < 4; tries++) {
      assert.ok(tries < 400, JSON.stringify(events));
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    assert.deepEqual(events.filter((event) => event.type === "app"), [{ type: "app", appId: "com.example.app" }, { type: "app", appId: null }]);
    assert.deepEqual(events.filter((event) => event.type === "log"), [
      { type: "log", reset: true, entries: [{ id: "1", time: "2026-12-30T10:11:12Z", text: "Tap" }] },
      { type: "log", reset: false, entries: [{ id: "2", time: "x", text: "Launch" }] },
    ]);
    session.detach();
    await Promise.all(streams.map((stream) => stream.closed || new Promise((resolve) => stream.once("close", resolve))));
    await assert.rejects(tools.openEvents(FOLD, () => {}), { code: "unsupported" });
  });
});

describe("the sources of devices", () => {
  let settings: any;
  let calls: [string, any][];
  const hosts = createDeviceHosts({ connection: { call: async (method: string, input: any) => {
    calls.push([method, input]);
    if (method === "server.getSettings") return structuredClone(settings);
    if (method === "server.updateSettings") return void Object.assign(settings, input.patch);
    if (method === "device.testHost") return { kind: input.target === "me" ? "local" : "ssh", platforms: [{ platform: "ios", available: true }, { platform: "android", available: false }] };
    if (method === "device.easAccount") return { signedInAs: "gil", credentialSource: "settings", apps: [{ id: "p1", fullName: "@gil/app" }] };
    if (method === "device.shutdown" && input.deviceId === "C") throw new Error("lost");
    return { devices: [
      { hostId: "local", id: "A", platform: "ios", booted: true, physical: false }, { hostId: "local", id: "B", platform: "ios", booted: false, physical: false },
      { hostId: "mini", id: "C", platform: "ios", booted: true, physical: false }, { hostId: "lab", id: "D", platform: "ios", booted: true, physical: true },
    ] };
  } } } as never);
  beforeEach(() => { settings = { deviceHosts: [], easDeviceHosts: [], simlockDeviceHosts: [] }; calls = []; });
  const expo = { kind: "expo", id: "e1", name: "Expo", maxMinutes: 30, idleMinutes: 10, maxDevices: 2 } as const;
  const lab = { kind: "simlock", id: "s1", name: "Lab", address: "https://lab.example:4700", maxDevices: 2, maxMinutes: 60 } as const;

  test("keeps every source when several change at once, and never shows a token", async () => {
    await Promise.all([
      hosts.save({ kind: "ssh", id: "mini", name: " Mini ", address: "dev@mini", port: 22 }),
      hosts.save({ kind: "ssh", id: "pro", name: "Pro", address: "pro" }),
      hosts.save({ ...expo, token: "secret" }),
    ]);
    assert.deepEqual(await hosts.list(), [{ kind: "ssh", id: "mini", name: "Mini", address: "dev@mini", port: 22 }, { kind: "ssh", id: "pro", name: "Pro", address: "pro" }, expo]);
    await hosts.save({ kind: "ssh", id: "pro", name: "Studio", address: "pro" });
    await hosts.remove("mini");
    assert.deepEqual(settings.deviceHosts, [{ kind: "ssh", id: "pro", label: "Studio", target: "pro" }]);
  });

  test("never lets T3 use the login of another program", async () => {
    await assert.rejects(hosts.save(expo), { code: "invalid", reason: "token" });
    await assert.rejects(hosts.save(lab), { code: "invalid", reason: "token" });
    await assert.rejects(hosts.check({ kind: "expo", token: " " }), { code: "invalid", reason: "token" });
    assert.ok(calls.every(([method]) => method === "server.getSettings"));
    settings.easDeviceHosts = [{ kind: "eas", id: "e1", accessToken: "" }];
    await assert.rejects(hosts.save(expo), { reason: "token" });
  });

  test("a saved token stays with its source, and does not go to another gateway", async () => {
    settings.simlockDeviceHosts = [{ kind: "simlock", id: "s1", gatewayUrl: lab.address, agentToken: "<redacted>" }];
    await hosts.save({ ...lab, maxDevices: 3 });
    assert.deepEqual([settings.simlockDeviceHosts[0].agentToken, settings.simlockDeviceHosts[0].maxLeases], ["<redacted>", 3]);
    await assert.rejects(hosts.save({ ...lab, address: "https://other.example" }), { reason: "token" });
  });

  test("names the wrong field", async () => {
    const wrong = async (source: object, reason: string) => assert.rejects(hosts.save(source as never), { code: "invalid", reason });
    await wrong({ ...lab, id: "local" }, "id");
    await wrong({ kind: "ssh", id: "x", name: "X", address: "-oProxyCommand=x" }, "address");
    await wrong({ kind: "ssh", id: "x", name: "X", address: "x", port: 0 }, "port");
    await wrong({ ...expo, token: "t", idleMinutes: 30 }, "idleMinutes");
    await wrong({ ...lab, token: "t", maxMinutes: 1 }, "maxMinutes");
  });

  test("checks a token, updates the tools and turns the devices off", async () => {
    assert.deepEqual(await hosts.check({ kind: "expo", token: "t" }), { signedInAs: "gil", apps: [{ id: "p1", name: "@gil/app" }] });
    await hosts.inspectTools();
    await hosts.updateTool("agent");
    await hosts.retry("mini");
    await hosts.finishSetUp();
    await hosts.turnOff();
    assert.deepEqual(calls, [
      ["device.easAccount", { accessToken: "t" }], ["device.list", { inspectOnly: true }], ["device.list", { updateTool: "agent" }],
      ["device.list", { retryHostId: "mini" }],
      ["device.configure", { onboardingCompleted: true }], ["device.configure", { enabled: false, agentAccessEnabled: false }],
    ]);
  });

  test("tests a computer over SSH without a change of the settings", async () => {
    const mini = { kind: "ssh", id: "mini", name: " Mini ", address: "dev@mini", port: 22 } as const;
    assert.deepEqual(await hosts.testComputer(mini), { thisComputer: false, platforms: ["ios"] });
    assert.deepEqual(calls, [["device.testHost", { kind: "ssh", id: "mini", label: "Mini", target: "dev@mini", port: 22 }]]);
    assert.equal((await hosts.testComputer({ ...mini, address: "me" })).thisComputer, true);
    await assert.rejects(hosts.testComputer({ ...mini, address: "-x" }), { code: "invalid", reason: "address" });
    await assert.rejects(hosts.testComputer({ ...expo, token: "t" }), { reason: "kind" });
  });

  test("stops every simulator that runs and tells which did not stop", async () => {
    assert.deepEqual(await hosts.stopAll(), { failed: ["mini/C"] });
    assert.deepEqual(calls.slice(1).map(([, input]) => input.deviceId), ["A", "C"]);
  });
});
