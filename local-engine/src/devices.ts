/**
 * Phones and simulators of this computer: the list, start and stop, the live screen, touches, keys and pictures.
 * T3's server owns the devices and proxies their streams at `/api/device-hub`. T3's web client decodes the
 * video itself; here this process reads the stream with T3's parsers and the screen gets plain frames,
 * so T3's address and token stay in this process.
 */
import type { Context } from "./context.ts";
import { AvccDemuxer, WS_METHODS, avcCodecString, extractPng, id, parseSemuPacket, scanAccessUnit, type RpcInput, type RpcStreamValue } from "./t3.ts";
import { LocalChatError, type DeviceButtonName, type DeviceInput, type DeviceOrientation, type DevicePoint, type DeviceScreenEvent, type DeviceTarget, type DevicesApi, type DevicesState, type LocalDevicePlatform } from "./types.ts";

type HubState = RpcStreamValue<typeof WS_METHODS.subscribeDeviceState>;

/** Skynet uses only this computer. T3 can also list devices of other machines. */
const HOST = "local";
/** A device that starts from the settings belongs to no chat. T3 uses the id only as the key of the session. */
const NO_CHAT = "skynet-devices";
const PLATFORMS = ["ios", "android"] as const;
const BASE = { ios: "/api/device-hub/vendor/serve-sim", android: "/api/device-hub/vendor/serve-emu" } as const;

const PICTURE_MS = 20_000;
const PICTURE_BYTES = 25 * 1024 * 1024;
const PRIME_MS = 2_000;
const SILENT_MS = 15_000;
const RETRY_MS = 1_000;
/** Failures in a row, without a frame between them, before the screen counts as lost. */
const MAX_FAILURES = 5;
/** `serve-sim` sends no time of a frame. T3 uses the same step of 60 frames per second. */
const FRAME_US = 16_667;

const TAG = { touch: 0x03, button: 0x04, key: 0x06, orientation: 0x07, screen: 0x82, admitted: 0x83 } as const;
const ROTATIONS: readonly DeviceOrientation[] = ["portrait", "landscape_left", "portrait_upside_down", "landscape_right"];

const ANDROID_KEYS: Record<string, number> = {
  ArrowUp: 19, ArrowDown: 20, ArrowLeft: 21, ArrowRight: 22, Tab: 61, Enter: 66, Backspace: 67,
  Delete: 112, Home: 122, End: 123, PageUp: 92, PageDown: 93,
};
const IOS_KEYS: Record<string, number> = {
  Enter: 0x28, Escape: 0x29, Backspace: 0x2a, Tab: 0x2b, Delete: 0x4c,
  ArrowRight: 0x4f, ArrowLeft: 0x50, ArrowDown: 0x51, ArrowUp: 0x52,
};
/** Usages 0x2c to 0x38 of a US keyboard, as [plain, with Shift]. 0x32 is a key of other keyboards. */
const IOS_SIGNS: Record<number, readonly [string, string]> = {
  0x2c: [" ", " "], 0x2d: ["-", "_"], 0x2e: ["=", "+"], 0x2f: ["[", "{"], 0x30: ["]", "}"], 0x31: ["\\", "|"],
  0x33: [";", ":"], 0x34: ["'", "\""], 0x35: ["`", "~"], 0x36: [",", "<"], 0x37: [".", ">"], 0x38: ["/", "?"],
};
const IOS_DIGITS = ["1!", "2@", "3#", "4$", "5%", "6^", "7&", "8*", "9(", "0)"];
const IOS_SHIFT = 0xe1;

const wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

/** The key of a US keyboard that types this character, or undefined when it has none. */
export function iosKey(key: string): { usage: number; shift: boolean } | undefined {
  if (IOS_KEYS[key] !== undefined) return { usage: IOS_KEYS[key], shift: false };
  if (/^[a-z]$/i.test(key)) return { usage: 0x04 + key.toLowerCase().charCodeAt(0) - 97, shift: key !== key.toLowerCase() };
  const digit = key.length === 1 ? IOS_DIGITS.findIndex((pair) => pair.includes(key)) : -1;
  if (digit >= 0) return { usage: 0x1e + digit, shift: IOS_DIGITS[digit]![1] === key };
  const sign = Object.entries(IOS_SIGNS).find(([, pair]) => pair.includes(key));
  return sign && { usage: Number(sign[0]), shift: sign[1][0] !== key };
}

/** The picture of an iOS simulator does not turn with the phone, and touches use the place on that picture. */
export function rawPoint({ x, y }: DevicePoint, orientation: DeviceOrientation, portraitPicture: boolean): DevicePoint {
  if (!portraitPicture || orientation === "portrait") return { x, y };
  if (orientation === "landscape_left") return { x: y, y: 1 - x };
  if (orientation === "landscape_right") return { x: 1 - y, y: x };
  return { x: 1 - x, y: 1 - y };
}

/** T3's state as the screens need it. */
export function devicesState(state: HubState): DevicesState {
  const enabled = state.hostStatus !== "disabled";
  const host = state.hosts.find((item) => item.id === HOST);
  const status = state.hostStatuses?.[HOST]?.status ?? state.hostStatus;
  const incomplete = new Set<string>(state.hostStatuses?.[HOST]?.incompletePlatforms ?? []);
  if (state.hostStatuses?.[HOST]?.androidDiscoveryIncomplete) incomplete.add("android");
  const starting = new Set((state.bootingDevices ?? []).filter((item) => item.hostId === HOST).map((item) => item.id as string));
  const own = state.devices.filter((device) => device.hostId === HOST);
  return {
    enabled,
    status: !enabled ? "off" : status === "failed" ? "failed" : status === "ready" ? "ready" : "preparing",
    devices: own.map((device) => ({
      id: device.id,
      name: device.name,
      version: device.version,
      platform: device.platform,
      physical: device.physical,
      state: device.booted ? "on" : starting.has(device.id) ? "starting" : "off",
    })),
    platforms: PLATFORMS.flatMap((platform): DevicesState["platforms"][number][] => {
      const known = host?.platforms.find((item) => item.platform === platform);
      if (!enabled || !known) return [];
      if (!known.available) return [{ platform, gap: platform === "ios" ? "xcode" : "android_sdk" }];
      const empty = !incomplete.has(platform) && !own.some((device) => device.platform === platform);
      return [{ platform, gap: !empty ? null : platform === "ios" ? "ios_runtime" : "android_device" }];
    }),
    agentsAllowed: state.agentAccessEnabled,
  };
}

function checkTarget(target: DeviceTarget): void {
  const { deviceId, platform } = target;
  if (typeof deviceId !== "string" || !/^[^-].{0,255}$/.test(deviceId) || !PLATFORMS.includes(platform)) {
    throw new LocalChatError("invalid", "The device is not valid.");
  }
}

function checkInput(input: DeviceInput): void {
  const isPoint = (point: DevicePoint | undefined) => [point?.x, point?.y].every((part) => typeof part === "number" && part >= 0 && part <= 1);
  const fits =
    input.type === "touch" ? isPoint(input.from) && isPoint(input.to)
    : input.type === "key" ? typeof input.key === "string" && input.key !== "" && input.key.length <= 32
    : input.type === "button" ? ["home", "back", "recents"].includes(input.button)
    : input.type === "rotate" || input.type === "refresh";
  if (!fits) throw new LocalChatError("invalid", "The input is not valid.");
}

export function createDevices({ connection, shell }: Context): DevicesApi {
  function address(platform: LocalDevicePlatform, path: string, query: Record<string, string> = {}): URL {
    const url = new URL(`${BASE[platform]}${path}`, connection.http.baseUrl);
    url.search = new URLSearchParams({ ...query, hostId: HOST }).toString();
    return url;
  }
  const headers = () => ({ authorization: connection.http.authorization });

  function socket(platform: LocalDevicePlatform, path: string, query: Record<string, string>): WebSocket {
    const url = address(platform, path, query);
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    // Node's WebSocket takes headers. The browser type does not know them.
    const ws = new WebSocket(url, { headers: headers() } as never);
    ws.binaryType = "arraybuffer";
    return ws;
  }

  const open = (target: DeviceTarget, boot: boolean) =>
    connection.call(WS_METHODS.deviceOpen, {
      threadId: id<never>(target.chatId ?? NO_CHAT), hostId: id(HOST), deviceId: id(target.deviceId), platform: target.platform, boot,
    });

  return {
    watch: (onChange, onError) => connection.subscribe(WS_METHODS.subscribeDeviceState, () => ({}), (state) => onChange(devicesState(state)), onError),

    async setUp() {
      await connection.call(WS_METHODS.deviceConfigure, { enabled: true });
    },

    async refresh() {
      await connection.call(WS_METHODS.deviceList, { retryHostId: id(HOST) });
    },

    async setAgentsAllowed(allowed) {
      await connection.call(WS_METHODS.deviceConfigure, { agentAccessEnabled: allowed });
    },

    async start(target) {
      checkTarget(target);
      if (target.chatId) await shell.ready();
      return { deviceId: (await open(target, true)).deviceId };
    },

    async stop(target) {
      checkTarget(target);
      await connection.call(WS_METHODS.deviceShutdown, { hostId: id(HOST), deviceId: id(target.deviceId), platform: target.platform });
    },

    async picture(target) {
      checkTarget(target);
      const failed = (cause?: unknown) => new LocalChatError("disconnected", "The device sent no picture.", { cause });
      const response = await fetch(address(target.platform, "/api/screenshot", { device: target.deviceId }), {
        method: "POST", headers: headers(), signal: AbortSignal.timeout(PICTURE_MS),
      }).catch((cause: unknown) => { throw failed(cause); });
      if (!response.ok) {
        await response.body?.cancel();
        throw failed();
      }
      const bytes = new Uint8Array(await response.arrayBuffer().catch((cause: unknown) => { throw failed(cause); }));
      const png = bytes.byteLength > PICTURE_BYTES ? null : extractPng(bytes);
      if (!png) throw failed();
      return { mimeType: "image/png", base64: Buffer.from(png).toString("base64") };
    },

    async openScreen(target, onEvent) {
      checkTarget(target);
      const { deviceId } = await open(target, false);
      const { platform } = target;
      const isIos = platform === "ios";
      const left = new AbortController();
      let failures = 0;
      let input: WebSocket | undefined;
      let admitted = false;
      let screen: { width: number; height: number; orientation: DeviceOrientation; inputUnavailable?: boolean } | undefined;
      let orientation: DeviceOrientation = "portrait";
      let video: AbortController | undefined;

      const close = () => {
        left.abort();
        video?.abort();
        input?.close();
      };
      const emit = (event: DeviceScreenEvent) => {
        if (!left.signal.aborted) onEvent(event);
      };
      const end = () => {
        if (left.signal.aborted) return;
        onEvent({ type: "ended" });
        close();
      };
      const again = async (connect: () => void) => {
        if (left.signal.aborted) return;
        if (++failures >= MAX_FAILURES) return end();
        await wait(RETRY_MS);
        if (!left.signal.aborted) connect();
      };
      const frame = (key: boolean, timestamp: number, data: Uint8Array) => {
        failures = 0;
        emit({ type: "frame", key, timestamp, data: Buffer.from(data).toString("base64") });
      };
      const send = (data: string | Uint8Array<ArrayBuffer>) => {
        if (input?.readyState !== WebSocket.OPEN || (isIos && !admitted)) throw new LocalChatError("disconnected", "The device takes no input now.");
        input.send(data);
      };
      const tagged = (tag: number, value: object) => send(new Uint8Array(Buffer.concat([Buffer.from([tag]), Buffer.from(JSON.stringify(value))])));

      /** Reads until `use` stops it, the server ends it, or no byte comes for a while. */
      async function read(path: string, stop: AbortController, silentMs: number, use: (bytes: Uint8Array) => boolean): Promise<Response> {
        let timer = setTimeout(() => stop.abort(), silentMs);
        try {
          const response = await fetch(address("ios", path), { headers: headers(), signal: stop.signal });
          if (!response.ok || !response.body) {
            await response.body?.cancel();
            return response;
          }
          for await (const bytes of response.body) {
            clearTimeout(timer);
            if (!use(bytes)) break;
            timer = setTimeout(() => stop.abort(), silentMs);
          }
          return response;
        } finally {
          clearTimeout(timer);
        }
      }

      async function iosVideo(): Promise<void> {
        const current = new AbortController();
        video = current;
        const demuxer = new AvccDemuxer();
        let time = 0;
        const response = await read(`/helper/${encodeURIComponent(deviceId)}/stream.avcc`, current, SILENT_MS, (bytes) => {
          for (const { type, payload } of demuxer.push(bytes)) {
            if (type === "description") emit({ type: "config", codec: avcCodecString(payload), description: Buffer.from(payload).toString("base64") });
            else if (type === "seed") emit({ type: "image", data: Buffer.from(payload).toString("base64") });
            else if (type === "keyframe" || type === "delta") frame(type === "keyframe", (time += FRAME_US), payload);
            else return false;
          }
          return true;
        }).catch(() => undefined);
        // A newer request for the video replaced this one.
        if (video !== current) return;
        // 409: the helper streams only by WebRTC, so a new try cannot help.
        if (response?.status === 409) return end();
        await again(() => void iosVideo());
      }

      async function iosInput(): Promise<void> {
        // The helper opens its input only after someone reads its picture.
        await read(`/helper/${encodeURIComponent(deviceId)}/stream.mjpeg`, new AbortController(), PRIME_MS, () => false).catch(() => {});
        if (left.signal.aborted) return;
        const ws = socket("ios", "/helper/ws", { device: deviceId });
        input = ws;
        admitted = false;
        ws.onmessage = ({ data }) => {
          if (!(data instanceof ArrayBuffer) || data.byteLength === 0) return;
          const bytes = Buffer.from(data);
          if (bytes[0] === TAG.admitted) admitted = true;
          else if (bytes[0] === TAG.screen) {
            try {
              screen = JSON.parse(bytes.toString("utf8", 1));
            } catch {
              return;
            }
            if (!screen || !ROTATIONS.includes(screen.orientation)) return void (screen = undefined);
            orientation = screen.orientation;
            emit({ type: "screen", width: screen.width, height: screen.height, orientation });
          } else return;
          emit({ type: "input", ready: admitted && !screen?.inputUnavailable });
        };
        ws.onclose = ({ code }) => {
          if (left.signal.aborted) return;
          admitted = false;
          emit({ type: "input", ready: false });
          // 4001: another program took the simulator.
          if (code === 4001) return end();
          void again(() => void iosInput());
        };
      }

      function android(): void {
        const ws = socket("android", "/ws", { device: deviceId, "frame-meta": "1" });
        input = ws;
        let codec: string | undefined;
        let time = 0;
        ws.onopen = () => emit({ type: "input", ready: true });
        ws.onmessage = ({ data }) => {
          if (typeof data === "string") {
            // The encoder started again: the next key frame brings the new picture size.
            if (data.includes('"video-session"')) codec = undefined;
            return;
          }
          const packet = parseSemuPacket(data as ArrayBuffer);
          const unit = scanAccessUnit(packet.data);
          const key = packet.isKey ?? unit.isKey;
          if (unit.sps) {
            const next = avcCodecString(unit.sps);
            if (next !== codec) emit({ type: "config", codec: next });
            codec = next;
          }
          if (codec) frame(key, (time = packet.timestamp ?? time + FRAME_US), packet.data);
        };
        ws.onclose = () => {
          if (left.signal.aborted) return;
          emit({ type: "input", ready: false });
          void again(android);
        };
      }

      const touch = (phase: "begin" | "move" | "end", point: DevicePoint) => {
        if (!isIos) return send(JSON.stringify({ type: "touch", action: { begin: "down", move: "move", end: "up" }[phase], ...point }));
        tagged(TAG.touch, { type: phase, ...rawPoint(point, orientation, !screen || screen.width <= screen.height) });
      };
      const press = async (button: DeviceButtonName) => {
        if (!isIos) return send(JSON.stringify({ type: button }));
        if (button === "back") throw new LocalChatError("unsupported", "An iPhone has no Back button.");
        tagged(TAG.button, { button: button === "home" ? "home" : "app_switcher" });
      };
      const type = async (key: string) => {
        // The browser reports held keys by name. They change the next character, which comes on its own.
        if (["Shift", "CapsLock", "Alt", "Control", "Meta"].includes(key)) return;
        if (!isIos) {
          if (key === "Escape") return send(JSON.stringify({ type: "back" }));
          if (ANDROID_KEYS[key] !== undefined) return send(JSON.stringify({ type: "key", keycode: ANDROID_KEYS[key] }));
          if ([...key].length === 1) return send(JSON.stringify({ type: "text", text: key }));
        }
        const found = isIos ? iosKey(key) : undefined;
        if (!found) throw new LocalChatError("unsupported", "The device cannot type this key.", { reason: "key" });
        if (found.shift) tagged(TAG.key, { type: "down", usage: IOS_SHIFT });
        tagged(TAG.key, { type: "down", usage: found.usage });
        tagged(TAG.key, { type: "up", usage: found.usage });
        if (found.shift) tagged(TAG.key, { type: "up", usage: IOS_SHIFT });
      };
      const drag = async (from: DevicePoint, to: DevicePoint) => {
        const steps = Math.hypot(to.x - from.x, to.y - from.y) < 0.02 ? 0 : 10;
        touch("begin", from);
        for (let step = 1; step <= steps; step++) {
          await wait(16);
          touch("move", { x: from.x + ((to.x - from.x) * step) / steps, y: from.y + ((to.y - from.y) * step) / steps });
        }
        if (steps === 0) await wait(40);
        touch("end", steps === 0 ? from : to);
      };
      const rotate = async () => {
        const next = ROTATIONS[(ROTATIONS.indexOf(orientation) + 1) % ROTATIONS.length]!;
        if (isIos) tagged(TAG.orientation, { orientation: next });
        else await connection.call(WS_METHODS.deviceAction, { hostId: id(HOST), deviceId: id(deviceId), type: "setOrientation", value: next } as RpcInput<typeof WS_METHODS.deviceAction>);
        orientation = next;
      };
      const refresh = async () => {
        if (!isIos) return send(JSON.stringify({ type: "reset-video", ack: false }));
        const old = video;
        void iosVideo();
        old?.abort();
      };

      if (isIos) {
        void iosVideo();
        void iosInput();
      } else android();

      let last: Promise<void> = Promise.resolve();
      return {
        reply(value) {
          checkInput(value);
          // One after the other: a key in the middle of a drag would lift the finger.
          const done = last.then(() =>
            value.type === "touch" ? drag(value.from, value.to)
            : value.type === "key" ? type(value.key)
            : value.type === "button" ? press(value.button)
            : value.type === "rotate" ? rotate()
            : refresh());
          last = done.catch(() => {});
          return done;
        },
        detach: close,
      };
    },
  };
}
