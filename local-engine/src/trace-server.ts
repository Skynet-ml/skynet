/** The user's own OpenTelemetry server. T3 exports to these addresses only, and only after the user entered one. */
import type { Context } from "./context.ts";
import { WS_METHODS } from "./t3.ts";
import { LocalChatError, type TraceServer, type TraceServerApi, type TraceSignal } from "./types.ts";

const FIELDS = { traces: "otlpTracesUrl", metrics: "otlpMetricsUrl", logs: "otlpLogsUrl" } as const satisfies Record<TraceSignal, string>;
const SIGNALS = Object.keys(FIELDS) as TraceSignal[];

function addressOf(signal: TraceSignal, url: string): string {
  const address = url.trim();
  if (!Object.hasOwn(FIELDS, signal) || !/^https?:\/\//i.test(address) || !URL.canParse(address))
    throw new LocalChatError("invalid", "The address must start with http:// or https://.");
  return address;
}

export function createTraceServer({ connection }: Pick<Context, "connection">): TraceServerApi {
  const toServer = (saved: Partial<Record<(typeof FIELDS)[TraceSignal], string | undefined>>, running: typeof saved): TraceServer => {
    const pick = (from: typeof saved) => Object.fromEntries(SIGNALS.map((signal) => [signal, from[FIELDS[signal]] ?? ""])) as TraceServer["saved"];
    return { saved: pick(saved), running: pick(running) };
  };
  const running = async () => (await connection.call(WS_METHODS.serverGetConfig, {})).observability;
  return {
    async read() {
      const [settings, now] = await Promise.all([connection.call(WS_METHODS.serverGetSettings, {}), running()]);
      return toServer(settings.observability, now);
    },

    async save(change) {
      const observability = Object.fromEntries(
        Object.entries(change).map(([signal, url]) => [
          FIELDS[signal as TraceSignal],
          url === "" ? "" : addressOf(signal as TraceSignal, url),
        ]),
      );
      const settings = await connection.call(WS_METHODS.serverUpdateSettings, { patch: { observability } });
      return toServer(settings.observability, await running());
    },

    async check(signal, url) {
      const answer = await connection.call(WS_METHODS.serverCheckOtlpEndpoint, { signal, url: addressOf(signal, url) });
      if (answer._tag === "Accepted") return { state: "connected", milliseconds: Math.round(answer.latencyMs) };
      if (answer._tag === "Rejected") return { state: "rejected", status: answer.status };
      return { state: answer.timedOut ? "timed_out" : "unreachable" };
    },
  };
}
