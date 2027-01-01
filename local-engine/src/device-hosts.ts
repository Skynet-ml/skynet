/**
 * Where devices come from: this computer, a computer over SSH, Expo or a Simlock gateway; and the setup and the
 * tools of each. T3 keeps the tokens. They go in and never come out.
 *
 * T3 looks for a login of the Expo program or of this computer when a source has no token. Skynet does not
 * use the login of another program, so a source needs its own token here.
 */
import type { Context } from "./context.ts";
import { deviceKey, LOCAL_HOST } from "./device-hub.ts";
import { unknownKind } from "./ids.ts";
import { WS_METHODS, id, isSecretReference, type RpcInput } from "./t3.ts";
import { LocalChatError, type DeviceHostsApi, type DeviceSource, type DeviceSourceInput } from "./types.ts";

type Patch = RpcInput<typeof WS_METHODS.serverUpdateSettings>["patch"];

const invalid = (field: string) => new LocalChatError("invalid", "The device source is not valid.", { reason: field });
/** A typed token, or where it is in a secret source. */
const entered = (token: DeviceSourceInput["token"]) => (isSecretReference(token) ? token : typeof token === "string" ? token.trim() : "");
const within = (value: unknown, least: number, most: number) => Number.isInteger(value) && (value as number) >= least && (value as number) <= most;

/** T3's rules, with the name of the field that breaks one. */
export function checkSource(source: DeviceSourceInput): void {
  if (typeof source.id !== "string" || !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$/.test(source.id) || source.id === LOCAL_HOST) throw invalid("id");
  if (typeof source.name !== "string" || !source.name.trim() || source.name.length > 200) throw invalid("name");
  switch (source.kind) {
    case "ssh":
      if (typeof source.address !== "string" || !/^[^\s-][^\s]*$/.test(source.address)) throw invalid("address");
      if (source.port !== undefined && !within(source.port, 1, 65_535)) throw invalid("port");
      if (source.keyFile !== undefined && (typeof source.keyFile !== "string" || !source.keyFile.trim())) throw invalid("keyFile");
      return;
    case "expo":
      if (!within(source.maxMinutes, 1, 115)) throw invalid("maxMinutes");
      if (!within(source.idleMinutes, 1, 60) || source.idleMinutes >= source.maxMinutes) throw invalid("idleMinutes");
      if (!within(source.maxDevices, 1, 20)) throw invalid("maxDevices");
      return;
    case "simlock":
      if (typeof source.address !== "string" || !/^https?:\/\/[^\s/]+\/?$/.test(source.address)) throw invalid("address");
      if (!within(source.maxDevices, 1, 20)) throw invalid("maxDevices");
      if (!within(source.maxMinutes, 5, 240)) throw invalid("maxMinutes");
      return;
    default:
      unknownKind("device source", source);
      throw invalid("kind");
  }
}

const put = <T extends { readonly id: string }>(list: readonly T[], item: T): T[] =>
  list.some((other) => other.id === item.id) ? list.map((other) => (other.id === item.id ? item : other)) : [...list, item];

const sshHost = (source: Extract<DeviceSource, { readonly kind: "ssh" }>) => ({
  kind: "ssh" as const, id: id<any>(source.id), label: source.name.trim(), target: source.address,
  ...(source.port !== undefined && { port: source.port }), ...(source.keyFile && { identityFile: source.keyFile.trim() }),
});

export function createDeviceHosts({ connection }: Context): DeviceHostsApi {
  const settings = () => connection.call(WS_METHODS.serverGetSettings, {});
  const change = (patch: Patch) => connection.call(WS_METHODS.serverUpdateSettings, { patch });
  let last: Promise<unknown> = Promise.resolve();
  /** Each change writes a whole list, so two at once would lose one. */
  const inOrder = <T>(work: () => Promise<T>): Promise<T> => {
    const done = last.then(work);
    last = done.catch(() => {});
    return done;
  };

  return {
    async list() {
      const { deviceHosts, easDeviceHosts, simlockDeviceHosts } = await settings();
      return [
        ...deviceHosts.map((host): DeviceSource => ({
          kind: "ssh", id: host.id, name: host.label, address: host.target,
          ...(host.port !== undefined && { port: host.port }), ...(host.identityFile && { keyFile: host.identityFile }),
        })),
        ...easDeviceHosts.map((host): DeviceSource => ({
          kind: "expo", id: host.id, name: host.label, maxMinutes: host.maxSessionMinutes, idleMinutes: host.idleMinutes,
          maxDevices: host.maxConcurrentSessions, ...(host.appId && { appId: host.appId }),
        })),
        ...simlockDeviceHosts.map((host): DeviceSource => ({
          kind: "simlock", id: host.id, name: host.label, address: host.gatewayUrl, maxDevices: host.maxLeases, maxMinutes: host.maxLeaseMinutes,
        })),
      ];
    },

    save: (source) => inOrder(async () => {
      checkSource(source);
      const { deviceHosts, easDeviceHosts, simlockDeviceHosts } = await settings();
      const label = source.name.trim();
      switch (source.kind) {
        case "ssh":
          await change({ deviceHosts: put(deviceHosts, sshHost(source)) } as Patch);
          return;
        case "expo": {
          // A saved token arrives without its value. T3 keeps it when the same entry comes back.
          const accessToken = entered(source.token) || easDeviceHosts.find((host) => host.id === source.id)?.accessToken;
          if (!accessToken) throw invalid("token");
          await change({ easDeviceHosts: put(easDeviceHosts, {
            kind: "eas", id: id(source.id), label, accessToken, maxSessionMinutes: source.maxMinutes, idleMinutes: source.idleMinutes,
            maxConcurrentSessions: source.maxDevices, ...(source.appId && { appId: source.appId }),
          } as never) } as Patch);
          return;
        }
        case "simlock": {
          const saved = simlockDeviceHosts.find((host) => host.id === source.id);
          // The saved token belongs to the saved gateway. Another gateway must not get it.
          const agentToken = entered(source.token) || (saved?.gatewayUrl === source.address ? saved.agentToken : undefined);
          if (!agentToken) throw invalid("token");
          await change({ simlockDeviceHosts: put(simlockDeviceHosts, {
            kind: "simlock", id: id(source.id), label, gatewayUrl: source.address, agentToken, maxLeases: source.maxDevices, maxLeaseMinutes: source.maxMinutes,
          } as never) } as Patch);
          return;
        }
        default:
          unknownKind("device source", source);
          throw invalid("kind");
      }
    }),

    remove: (sourceId) => inOrder(async () => {
      const { deviceHosts, easDeviceHosts, simlockDeviceHosts } = await settings();
      const others = <T extends { readonly id: string }>(list: readonly T[]) => list.filter((host) => host.id !== sourceId);
      await change({
        ...(others(deviceHosts).length < deviceHosts.length && { deviceHosts: others(deviceHosts) }),
        ...(others(easDeviceHosts).length < easDeviceHosts.length && { easDeviceHosts: others(easDeviceHosts) }),
        ...(others(simlockDeviceHosts).length < simlockDeviceHosts.length && { simlockDeviceHosts: others(simlockDeviceHosts) }),
      } as Patch);
    }),

    async check(input) {
      const token = entered(input.token);
      if (!token) throw invalid("token");
      if (input.kind === "expo") {
        const { signedInAs, apps } = await connection.call(WS_METHODS.deviceEasAccount, { accessToken: token });
        return { signedInAs, apps: apps.map((app) => ({ id: app.id, name: app.fullName })) };
      }
      const { signedInAs } = await connection.call(WS_METHODS.deviceSimlockIdentity, { gatewayUrl: input.address, agentToken: token });
      return { signedInAs, apps: [] };
    },

    async testComputer(source) {
      checkSource(source);
      if (source.kind !== "ssh") throw invalid("kind");
      const { kind, platforms } = await connection.call(WS_METHODS.deviceTestHost, sshHost(source));
      return { thisComputer: kind === "local", platforms: platforms.filter((item) => item.available).map((item) => item.platform) };
    },

    async retry(sourceId) {
      await connection.call(WS_METHODS.deviceList, { retryHostId: id(sourceId) });
    },

    async inspectTools() {
      await connection.call(WS_METHODS.deviceList, { inspectOnly: true });
    },

    async updateTool(tool) {
      await connection.call(WS_METHODS.deviceList, { updateTool: tool });
    },

    async finishSetUp() {
      await connection.call(WS_METHODS.deviceConfigure, { onboardingCompleted: true });
    },

    async turnOff() {
      await connection.call(WS_METHODS.deviceConfigure, { enabled: false, agentAccessEnabled: false });
    },

    async stopAll() {
      const { devices } = await connection.call(WS_METHODS.deviceList, {});
      const running = devices.filter((device) => device.booted && !device.physical);
      const results = await Promise.allSettled(running.map((device) =>
        connection.call(WS_METHODS.deviceShutdown, { hostId: device.hostId, deviceId: device.id, platform: device.platform })));
      return { failed: running.filter((_, index) => results[index]!.status === "rejected").map((device) => deviceKey(device.hostId, device.id)) };
    },
  };
}
