/**
 * Phones and simulators, of this computer and of the other hosts that the user added: the list, start and stop, the live screen, touches, keys and pictures.
 * T3's server owns the devices and proxies their streams at `/api/device-hub`. T3's web client decodes the
 * video itself; here this process reads the stream with T3's parsers and the screen gets plain frames,
 * so T3's address and token stay in this process.
 */
import type { Context } from "./context.ts";
import { deviceKey, devicePlace, hubAddress, LOCAL_HOST, NO_CHAT, PLATFORMS, type DevicePlace } from "./device-hub.ts";
import { changeProjectSettings, projectSettings } from "./project-settings.ts";
import { projectFor } from "./project.ts";
import { AvccDemuxer, WS_METHODS, avcCodecString, extractPng, id, parseSemuPacket, scanAccessUnit, type RpcInput, type RpcStreamValue } from "./t3.ts";
import { LocalChatError, type BrowserAccess, type DeviceButtonName, type DeviceHost, type DeviceInput, type DeviceOrientation, type DevicePoint, type DeviceScreenEvent, type DeviceTarget, type DevicesApi, type DevicesState, type FoldPosition } from "./types.ts";

const FOLD_ANGLES: Partial<Record<FoldPosition, number>> = { closed: 0, book: 90, open: 180 };

interface Screen {
  width: number;
  height: number;
  orientation: DeviceOrientation;
  inputUnavailable?: boolean;
  /** 1 is the small screen on the outside. */
  screenId?: number;
  supportsHingeAngle?: boolean;
  hingeAngle?: number;
  hingePose?: FoldPosition | null;
}

type HubState = RpcStreamValue<typeof WS_METHODS.subscribeDeviceState>;

const PICTURE_MS = 20_000;
const PICTURE_BYTES = 25 * 1024 * 1024;
const PRIME_MS = 2_000;
const SILENT_MS = 15_000;
const RETRY_MS = 1_000;
const FOLD_MS = 5_000;
/** Failures in a row, without a frame between them, before the screen counts as lost. */
const MAX_FAILURES = 5;
/** `serve-sim` sends no time of a frame. T3 uses the same step of 60 frames per second. */
const FRAME_US = 16_667;

const TAG = { touch: 0x03, button: 0x04, key: 0x06, orientation: 0x07, hinge: 0x10, screen: 0x82, admitted: 0x83, hingeReply: 0x90 } as const;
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

const KINDS = { local: "local", ssh: "ssh", eas: "expo", simlock: "simlock" } as const;
const hostStatus = (status: string | undefined): DeviceHost["status"] =>
  status === "disabled" ? "off" : status === "failed" || status === "ready" ? status : "preparing";

/** T3's state as the screens need it. */
export function devicesState(state: HubState): DevicesState {
  const enabled = state.hostStatus !== "disabled";
  const host = state.hosts.find((item) => item.id === LOCAL_HOST);
  const status = state.hostStatuses?.[LOCAL_HOST]?.status ?? state.hostStatus;
  const incompleteOn = (hostId: string) => {
    const known = state.hostStatuses?.[hostId];
    return PLATFORMS.filter((platform) => known?.incompletePlatforms?.includes(platform) || (platform === "android" && known?.androidDiscoveryIncomplete));
  };
  const incomplete = incompleteOn(LOCAL_HOST);
  const detailOf = (hostId: string) => state.hostStatuses?.[hostId]?.detail ?? (hostId === LOCAL_HOST ? state.hostStatusDetail : undefined);
  const starting = new Set((state.bootingDevices ?? []).map((item) => deviceKey(item.hostId, item.id)));
  const own = state.devices.filter((device) => device.hostId === LOCAL_HOST);
  return {
    enabled,
    status: !enabled ? "off" : status === "failed" ? "failed" : status === "ready" ? "ready" : "preparing",
    setUpDone: state.onboardingCompleted,
    hosts: state.hosts.map((item): DeviceHost => {
      const detail = detailOf(item.id);
      const missing = incompleteOn(item.id);
      return {
        id: item.id,
        name: item.label,
        kind: KINDS[item.kind],
        status: !enabled ? "off" : hostStatus(state.hostStatuses?.[item.id]?.status ?? (item.id === LOCAL_HOST ? state.hostStatus : undefined)),
        platforms: item.platforms.filter((platform) => platform.available).map((platform) => platform.platform),
        ...(enabled && detail && { detail }),
        ...(enabled && missing.length > 0 && { incomplete: missing }),
        ...(item.tools && { tools: { hub: item.tools.hub, agent: item.tools.agent } }),
      };
    }),
    toolsUpdate: state.supportsToolUpdate === true,
    devices: state.devices.map((device) => ({
      id: deviceKey(device.hostId, device.id),
      host: device.hostId,
      name: device.name,
      version: device.version,
      platform: device.platform,
      physical: device.physical,
      state: device.booted ? "on" : starting.has(deviceKey(device.hostId, device.id)) ? "starting" : "off",
    })),
    platforms: PLATFORMS.flatMap((platform): DevicesState["platforms"][number][] => {
      const known = host?.platforms.find((item) => item.platform === platform);
      if (!enabled || !known) return [];
      if (!known.available) return [{ platform, gap: platform === "ios" ? "xcode" : "android_sdk" }];
      const empty = !incomplete.includes(platform) && !own.some((device) => device.platform === platform);
      return [{ platform, gap: !empty ? null : platform === "ios" ? "ios_runtime" : "android_device" }];
    }),
    agentsAllowed: state.agentAccessEnabled,
  };
}

function checkInput(input: DeviceInput): void {
  const isPoint = (point: DevicePoint | undefined) => [point?.x, point?.y].every((part) => typeof part === "number" && part >= 0 && part <= 1);
  const fits =
    input.type === "touch" ? isPoint(input.from) && isPoint(input.to)
    : input.type === "key" ? typeof input.key === "string" && input.key !== "" && input.key.length <= 32
    : input.type === "button" ? ["home", "back", "recents"].includes(input.button)
    : input.type === "fold" ? ["closed", "book", "open", "laptop", "tent"].includes(input.position)
    : input.type === "rotate" || input.type === "refresh";
  if (!fits) throw new LocalChatError("invalid", "The input is not valid.");
}

function hingeOf(screen: Screen): Extract<DeviceScreenEvent, { type: "screen" }>["hinge"] {
  if (!screen.supportsHingeAngle) return undefined;
  const { hingeAngle, hingePose, screenId } = screen;
  return { angle: hingeAngle ?? (screenId === 1 ? 0 : 180), stand: hingePose === "laptop" || hingePose === "tent" ? hingePose : null };
}

export function createDevices(context: Context): DevicesApi {
  const { connection, shell } = context;
  /** The chats that have a device open, from T3's last state. */
  let sessions: HubState["sessions"] = [];
  async function access(project: string | undefined): Promise<BrowserAccess> {
    const { own, general } = await projectSettings(connection, project ?? "");
    return { on: general.enableAgentDeviceAccess, folder: own.enableAgentDeviceAccess ?? null };
  }
  const address = (place: DevicePlace, platform: DeviceTarget["platform"], path: string, query?: Record<string, string>) =>
    hubAddress(connection, place.host, platform, path, query);
  const headers = () => ({ authorization: connection.http.authorization });

  function socket(place: DevicePlace, platform: DeviceTarget["platform"], path: string, query: Record<string, string>): WebSocket {
    const url = address(place, platform, path, query);
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    // Node's WebSocket takes headers. The browser type does not know them.
    const ws = new WebSocket(url, { headers: headers() } as never);
    ws.binaryType = "arraybuffer";
    return ws;
  }

  const open = async (target: DeviceTarget, boot: boolean): Promise<DevicePlace> => {
    const { host, deviceId } = devicePlace(target);
    const opened = await connection.call(WS_METHODS.deviceOpen, {
      threadId: id<never>(target.chatId ?? NO_CHAT), hostId: id(host), deviceId: id(deviceId), platform: target.platform, boot,
    });
    // A new lease or a started emulator has another id than the entry of the list.
    return { host, deviceId: opened.deviceId };
  };

  return {
    watch: (onChange, onError) => connection.subscribe(WS_METHODS.subscribeDeviceState, () => ({}), (state) => {
      sessions = state.sessions;
      onChange(devicesState(state));
    }, onError),

    async setUp() {
      await connection.call(WS_METHODS.deviceConfigure, { enabled: true });
    },

    async refresh() {
      await connection.call(WS_METHODS.deviceList, { retryHostId: id(LOCAL_HOST) });
    },

    async setAgentsAllowed(allowed) {
      await connection.call(WS_METHODS.deviceConfigure, { agentAccessEnabled: allowed });
    },

    async agentAccess(folder) {
      await shell.ready();
      return access(folder === undefined ? undefined : shell.projectIdForFolder(folder));
    },

    async setAgentAccess({ on, folder }) {
      let project: string | undefined;
      if (folder !== undefined) {
        project = await projectFor(context, folder);
        await changeProjectSettings(connection, project, { enableAgentDeviceAccess: on ?? undefined });
      } else if (on === null) throw new LocalChatError("invalid", "Only a folder can follow the general choice.");
      else await connection.call(WS_METHODS.deviceConfigure, { agentAccessEnabled: on });
      return access(project);
    },

    async start(target) {
      devicePlace(target);
      if (target.chatId) await shell.ready();
      const { host, deviceId } = await open(target, true);
      return { deviceId: deviceKey(host, deviceId) };
    },

    async stop(target) {
      const { host, deviceId } = devicePlace(target);
      const { chatId } = target;
      // The close also takes the device from the agent of the chat. T3 refuses it for a chat that has no session.
      if (chatId && sessions.some((item) => item.threadId === chatId && item.hostId === host && item.deviceId === deviceId)) {
        await connection.call(WS_METHODS.deviceClose, { threadId: id<never>(chatId), hostId: id(host), deviceId: id(deviceId), shutdown: true });
        return;
      }
      await connection.call(WS_METHODS.deviceShutdown, { hostId: id(host), deviceId: id(deviceId), platform: target.platform });
    },

    async picture(target) {
      const place = devicePlace(target);
      const failed = (cause?: unknown) => new LocalChatError("disconnected", "The device sent no picture.", { cause });
      const response = await fetch(address(place, target.platform, "/api/screenshot", { device: place.deviceId }), {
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
      const place = await open(target, false);
      const { deviceId } = place;
      const { platform } = target;
      const isIos = platform === "ios";
      const left = new AbortController();
      let failures = 0;
      let input: WebSocket | undefined;
      let admitted = false;
      let screen: Screen | undefined;
      let folds = 0;
      let folding: { id: number; done(error?: LocalChatError): void } | undefined;
      /** Was the phone upright when it went onto its stand? A fold turns it back first. */
      let standUpright = true;
      let orientation: DeviceOrientation = "portrait";
      let video: AbortController | undefined;

      const close = () => {
        left.abort();
        video?.abort();
        input?.close();
        folding?.done(new LocalChatError("disconnected", "The screen is closed."));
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
          const response = await fetch(address(place, "ios", path), { headers: headers(), signal: stop.signal });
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
        const ws = socket(place, "ios", "/helper/ws", { device: deviceId });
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
            const hinge = hingeOf(screen);
            const shown = { type: "screen" as const, width: screen.width, height: screen.height, orientation, ...(hinge && { hinge }) };
            emit(shown);
          } else if (bytes[0] === TAG.hingeReply) {
            let reply: { requestId?: number; ok?: boolean } | null;
            try {
              reply = JSON.parse(bytes.toString("utf8", 1));
            } catch {
              return;
            }
            if (folding && reply?.requestId === folding.id) folding.done(reply.ok ? undefined : new LocalChatError("refused", "The simulator did not fold."));
            return;
          } else return;
          emit({ type: "input", ready: admitted && !screen?.inputUnavailable });
        };
        ws.onclose = ({ code }) => {
          if (left.signal.aborted) return;
          admitted = false;
          folding?.done(new LocalChatError("disconnected", "The device takes no input now."));
          emit({ type: "input", ready: false });
          // 4001: another program took the simulator.
          if (code === 4001) return end();
          void again(() => void iosInput());
        };
      }

      function android(): void {
        const ws = socket(place, "android", "/ws", { device: deviceId, "frame-meta": "1" });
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
        else await connection.call(WS_METHODS.deviceAction, { hostId: id(place.host), deviceId: id(deviceId), type: "setOrientation", value: next } as RpcInput<typeof WS_METHODS.deviceAction>);
        orientation = next;
      };
      const fold = async (position: FoldPosition) => {
        const hinge = screen && hingeOf(screen);
        if (!isIos || !screen || !hinge) throw new LocalChatError("unsupported", "This device has no hinge.");
        const outside = screen.screenId === 1;
        const angle = FOLD_ANGLES[position];
        if (angle === undefined) {
          if (!hinge.stand) standUpright = outside !== orientation.startsWith("landscape");
        } else if (hinge.stand) {
          const held: DeviceOrientation = outside ? (standUpright ? "portrait" : "landscape_left") : standUpright ? "landscape_left" : "portrait_upside_down";
          tagged(TAG.orientation, { orientation: held });
          orientation = held;
        }
        const requestId = ++folds;
        await new Promise<void>((resolve, reject) => {
          const done = (error?: LocalChatError) => {
            clearTimeout(timer);
            folding = undefined;
            if (error) reject(error);
            else resolve();
          };
          const timer = setTimeout(() => done(new LocalChatError("disconnected", "The simulator did not answer.")), FOLD_MS);
          folding = { id: requestId, done };
          try {
            tagged(TAG.hinge, { requestId, command: angle === undefined ? { control: "pose", value: position } : { control: "angle", value: angle } });
          } catch (error) {
            done(error as LocalChatError);
          }
        });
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
            : value.type === "fold" ? fold(value.position)
            : refresh());
          last = done.catch(() => {});
          return done;
        },
        detach: close,
      };
    },
  };
}
