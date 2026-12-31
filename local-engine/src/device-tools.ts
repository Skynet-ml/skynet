/**
 * The tools panel of a device: its settings, apps, permissions, location, push messages, the names of the
 * elements on the screen, the fold of a folding phone and the event log. T3's hub does the work.
 */
import type { Context } from "./context.ts";
import { devicePlace, hubAddress, type DevicePlace } from "./device-hub.ts";
import { WS_METHODS, id, type RpcInput, type RpcSuccess } from "./t3.ts";
import { LocalChatError, type DeviceDetail, type DeviceElement, type DeviceEvent, type DeviceFold, type DeviceTarget, type DeviceToolsApi } from "./types.ts";

const READ_MS = 10_000;
/** A fold moves the phone's screens one after the other. T3 waits the same time. */
const FOLD_MS = 12_000;
const RETRY_MS = 3_000;
const MAX_ELEMENTS = 500;
const MAX_EVENTS = 100;

type Json = Record<string, unknown>;
const isObject = (value: unknown): value is Json => typeof value === "object" && value !== null && !Array.isArray(value);
const text = (value: unknown): string => (typeof value === "string" ? value.trim() : "");
const isNumber = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);

/** A box that covers the screen names the whole app and hides every other one. */
const coversScreen = (box: { width: number; height: number }) => box.width >= 0.95 && box.height >= 0.9;

function placed(label: string, x: number, y: number, width: number, height: number): DeviceElement[] {
  const inside = [x, y, width, height].every(isNumber) && width > 0 && height > 0 && x < 1 && y < 1 && x + width > 0 && y + height > 0;
  return inside && !coversScreen({ width, height }) ? [{ label, x, y, width, height }] : [];
}

/** The elements of an iPhone's screen, from 0 to 1. */
export function iosElements(answer: unknown): DeviceElement[] {
  const found: DeviceElement[] = [];
  for (const root of Array.isArray(answer) ? answer : [answer]) {
    if (!isObject(root) || !isObject(root["frame"])) continue;
    const screen = root["frame"] as Json;
    const [left, top, width, height] = [screen["x"], screen["y"], screen["width"], screen["height"]];
    if (!isNumber(left) || !isNumber(top) || !isNumber(width) || !isNumber(height) || width <= 0 || height <= 0) continue;
    const queue: unknown[] = [root];
    while (queue.length > 0 && found.length < MAX_ELEMENTS) {
      const node = queue.shift();
      if (!isObject(node)) continue;
      if (Array.isArray(node["children"])) queue.push(...node["children"]);
      const frame = node["frame"];
      if (!isObject(frame)) continue;
      const label = text(node["AXLabel"]) || text(node["AXUniqueId"]) || text(node["type"]);
      found.push(...placed(label, ((frame["x"] as number) - left) / width, ((frame["y"] as number) - top) / height, (frame["width"] as number) / width, (frame["height"] as number) / height));
    }
  }
  return found;
}

/** The elements of an Android screen, from 0 to 1. The first node is the screen. */
export function androidElements(answer: unknown): DeviceElement[] {
  const nodes = isObject(answer) && Array.isArray(answer["nodes"]) ? answer["nodes"].filter(isObject) : [];
  const screen = nodes[0]?.["bounds"];
  if (!isObject(screen) || !isNumber(screen["right"]) || !isNumber(screen["bottom"])) return [];
  const [left, top] = [Number(screen["left"] ?? 0), Number(screen["top"] ?? 0)];
  const [width, height] = [screen["right"] - left, screen["bottom"] - top];
  if (width <= 0 || height <= 0) return [];
  return nodes.slice(1).flatMap((node) => {
    const box = node["bounds"];
    const named = text(node["text"]) || text(node["contentDescription"]);
    if (!isObject(box) || (!named && node["clickable"] !== true)) return [];
    const label = named || text(node["id"]) || text(node["className"]).split(".").at(-1)!;
    const [x, y] = [box["left"] as number, box["top"] as number];
    return placed(label, (x - left) / width, (y - top) / height, ((box["right"] as number) - x) / width, ((box["bottom"] as number) - y) / height);
  }).slice(0, MAX_ELEMENTS);
}

function toFold(answer: unknown): DeviceFold | null {
  const fold = isObject(answer) && answer["ok"] === true ? answer["fold"] : undefined;
  if (!isObject(fold) || fold["supported"] !== true) return null;
  const angle = fold["hingeAngle"];
  return { closed: isNumber(angle) ? angle === 0 : fold["posture"] === "closed", angle: isNumber(angle) ? angle : null };
}

/** Names each setting, so that a new one of T3 does not reach the screens by chance. */
function toDetail({ settings, foregroundApp }: RpcSuccess<typeof WS_METHODS.deviceDetail>): DeviceDetail {
  const { appearance, textSize, reduceMotion, increaseContrast, reduceTransparency, showBorders, voiceOver, liquidGlass, colorFilter, networkEnabled } = settings;
  const known = { appearance, textSize, reduceMotion, increaseContrast, reduceTransparency, showBorders, voiceOver, liquidGlass, colorFilter, networkEnabled };
  return {
    settings: Object.fromEntries(Object.entries(known).filter(([, value]) => value !== undefined)) as DeviceDetail["settings"],
    foregroundApp: foregroundApp && { appId: foregroundApp.id },
  };
}

const toEntry = (value: unknown): { id: string; time: string; text: string }[] => {
  if (!isObject(value)) return [];
  const summary = text(value["summary"]) || text(value["msg"]);
  return summary ? [{ id: String(value["id"] ?? `${String(value["timestamp"])}-${summary}`), time: text(value["timestamp"]), text: summary }] : [];
};

export function createDeviceTools({ connection }: Context): DeviceToolsApi {
  const headers = () => ({ authorization: connection.http.authorization });
  const lost = (cause?: unknown) => new LocalChatError("disconnected", "The device did not answer.", { cause });

  async function read(place: DevicePlace, platform: DeviceTarget["platform"], path: string, query: Record<string, string>, init: RequestInit = {}, limit = READ_MS): Promise<unknown> {
    const response = await fetch(hubAddress(connection, place.host, platform, path, query), {
      ...init, headers: { ...headers(), ...init.headers }, signal: AbortSignal.timeout(limit),
    }).catch((cause: unknown) => { throw lost(cause); });
    if (!response.ok) {
      await response.body?.cancel();
      throw lost();
    }
    return response.json().catch((cause: unknown) => { throw lost(cause); });
  }

  /** Reads the server-sent events of one address until the reader leaves. */
  async function follow(url: URL, stop: AbortSignal, use: (value: unknown) => void): Promise<void> {
    while (!stop.aborted) {
      try {
        const response = await fetch(url, { headers: { ...headers(), accept: "text/event-stream" }, signal: stop });
        if (response.ok && response.body) {
          let rest = "";
          for await (const part of response.body.pipeThrough(new TextDecoderStream())) {
            const blocks = (rest + part).split(/\r?\n\r?\n/);
            rest = blocks.pop()!;
            for (const block of blocks) {
              const data = block.split(/\r?\n/).filter((line) => line.startsWith("data:")).map((line) => line.slice(5).trim()).join("\n");
              if (!data) continue;
              try {
                use(JSON.parse(data));
              } catch (error) {
                // One damaged event does not end the log.
                if (!(error instanceof SyntaxError)) throw error;
              }
            }
          }
        } else await response.body?.cancel();
      } catch {
        // The hub or the device went away. The next try finds it again.
      }
      if (!stop.aborted) await new Promise((resolve) => setTimeout(resolve, RETRY_MS));
    }
  }

  return {
    async detail(target) {
      const { host, deviceId } = devicePlace(target);
      return toDetail(await connection.call(WS_METHODS.deviceDetail, { hostId: id(host), deviceId: id(deviceId) }));
    },

    async act(target, action) {
      const { host, deviceId } = devicePlace(target);
      return toDetail(await connection.call(WS_METHODS.deviceAction, { ...action, hostId: id(host), deviceId: id(deviceId) } as RpcInput<typeof WS_METHODS.deviceAction>));
    },

    async elements(target) {
      const place = devicePlace(target);
      return target.platform === "ios"
        ? iosElements(await read(place, "ios", `/helper/${encodeURIComponent(place.deviceId)}/ax`, {}))
        : androidElements(await read(place, "android", "/api/accessibility", { device: place.deviceId }));
    },

    async fold(target) {
      const place = devicePlace(target);
      return target.platform === "ios" ? null : toFold(await read(place, "android", "/api/fold", { device: place.deviceId }));
    },

    async setFold(target, closed) {
      const place = devicePlace(target);
      if (target.platform === "ios") throw new LocalChatError("unsupported", "This phone does not fold.");
      const fold = toFold(await read(place, "android", "/api/fold", { device: place.deviceId }, {
        method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ posture: closed ? "closed" : "opened" }),
      }, FOLD_MS));
      if (!fold) throw new LocalChatError("unsupported", "This phone does not fold.");
      return fold;
    },

    async openEvents(target, onEvent) {
      const place = devicePlace(target);
      if (target.platform !== "ios") throw new LocalChatError("unsupported", "Only an iPhone simulator has an event log.");
      const left = new AbortController();
      const emit = (event: DeviceEvent) => {
        if (!left.signal.aborted) onEvent(event);
      };
      const query = { device: place.deviceId };
      void follow(hubAddress(connection, place.host, "ios", "/appstate", query), left.signal, (value) =>
        emit({ type: "app", appId: (isObject(value) && text(value["bundleId"])) || null }));
      void follow(hubAddress(connection, place.host, "ios", "/api/event-log/events", { ...query, limit: String(MAX_EVENTS) }), left.signal, (value) => {
        if (!isObject(value)) return;
        if (Array.isArray(value["events"])) emit({ type: "log", reset: true, entries: value["events"].flatMap(toEntry).slice(-MAX_EVENTS) });
        else {
          const entries = toEntry(value["event"]);
          if (entries.length > 0) emit({ type: "log", reset: false, entries });
        }
      });
      return { detach: () => left.abort() };
    },
  };
}
