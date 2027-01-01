import { describe, expect, it } from "vitest";
import { refuseRenamedServers } from "../src/main/app-requests";

type Listener = (details: { url: string }, callback: (answer: { cancel: boolean }) => void) => void;

const ADDRESSES: Record<string, string> = { "evil.test": "127.0.0.1", "six.test": "::1", "good.test": "93.184.216.34" };

function filter() {
  let listener!: Listener;
  const looked: string[] = [];
  const ses = {
    webRequest: { onBeforeRequest: (given: Listener) => void (listener = given) },
    resolveHost: async (host: string) => {
      looked.push(host);
      if (!ADDRESSES[host]) throw new Error("no such host");
      return { endpoints: [{ address: ADDRESSES[host], family: "ipv4" }] };
    },
  };
  refuseRenamedServers(ses as never);
  const cancelled = (url: string) => new Promise<boolean>((resolve) => listener({ url }, ({ cancel }) => resolve(cancel)));
  return { cancelled, looked };
}

describe("refuseRenamedServers", () => {
  it("stops a public name that points at a server of the app", async () => {
    const { cancelled } = filter();
    for (const url of ["http://evil.test:8000/v1", "ws://evil.test:8000/ws", "http://six.test:3000/", "http://unknown.test:8000/"])
      expect(await cancelled(url), url).toBe(true);
  });

  it("stops such a name on every port, because the engine picks its own", async () => {
    const { cancelled } = filter();
    for (const url of ["http://evil.test:48140/api", "ws://evil.test:48140/ws", "http://EVIL.test/"]) expect(await cancelled(url), url).toBe(true);
  });

  it("lets the app and every other address through, without a look-up for the app", async () => {
    const { cancelled, looked } = filter();
    for (const url of ["http://127.0.0.1:8000/v1", "http://localhost:3000/", "https://evil.test/", "file:///app/index.html", "data:,x", "blob:null/1"])
      expect(await cancelled(url), url).toBe(false);
    expect(looked).toEqual([]);
    expect(await cancelled("http://good.test:8000/")).toBe(false);
  });
});
