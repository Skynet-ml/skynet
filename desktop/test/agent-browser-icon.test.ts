import { createServer } from "node:http";
import type { AddressInfo } from "node:net";

import { describe, expect, it, vi } from "vitest";

import { fetchIcon, getPinned, ICON_MAX_BYTES, type IconAnswer, iconData, type IconNetwork, isPublicAddress, TabIcon } from "../src/main/agent-browser-icon";

function png(side = 16, mark = 0): Buffer {
  const data = Buffer.alloc(40);
  Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]).copy(data);
  data.writeUInt32BE(13, 8);
  data.write("IHDR", 12);
  data.writeUInt32BE(side, 16);
  data.writeUInt32BE(side, 20);
  data[30] = mark;
  return data;
}
const asUrl = (data: Buffer, type = "image/png") => `data:${type};base64,${data.toString("base64")}`;
const ok = (body: Buffer): IconAnswer => ({ status: 200, location: null, body });
const moved = (location: string): IconAnswer => ({ status: 302, location, body: Buffer.alloc(0) });

function fakeNetwork(answers: Record<string, IconAnswer | Promise<IconAnswer>>, hosts: Record<string, string[]> = {}) {
  const asked: string[] = [];
  const signals: AbortSignal[] = [];
  const addresses: (string | null)[] = [];
  const network: IconNetwork = {
    get: async (url, _limit, signal, address) => {
      asked.push(url);
      addresses.push(address);
      signals.push(signal);
      return answers[url] ?? { status: 404, location: null, body: Buffer.alloc(0) };
    },
    resolve: async (host) => hosts[host] ?? ["93.184.216.34"],
    blockedOrigins: () => ["https://app.skynet.test", "http://localhost:3000"],
  };
  return { network, asked, signals, addresses };
}
const get = (raw: string, page: string, network: IconNetwork) => fetchIcon(raw, page, network, new AbortController().signal);

/** An ICO file with these pictures. */
function ico(...pictures: Buffer[]): Buffer {
  const head = Buffer.alloc(6 + pictures.length * 16);
  head.writeUInt16LE(1, 2);
  head.writeUInt16LE(pictures.length, 4);
  let at = head.length;
  pictures.forEach((picture, index) => {
    head.writeUInt32LE(at, 6 + index * 16 + 12);
    at += picture.length;
  });
  return Buffer.concat([head, ...pictures]);
}
function bitmap(width: number, height: number, { header = 40, compression = 0 } = {}): Buffer {
  const data = Buffer.alloc(40);
  data.writeUInt32LE(header, 0);
  data.writeInt32LE(width, 4);
  data.writeInt32LE(height * 2, 8);
  data.writeUInt32LE(compression, 16);
  return data;
}

describe("iconData", () => {
  it("reads PNG and ICO files", () => {
    expect(iconData(png())).toBe(asUrl(png()));
    for (const file of [ico(png(48)), ico(bitmap(32, 32), png(256))]) expect(iconData(file)).toBe(asUrl(file, "image/x-icon"));
  });

  it("refuses an ICO file when one picture is large or not plain", () => {
    for (const picture of [png(9000), bitmap(9000, 16), bitmap(16, 9000), bitmap(16, -16), bitmap(0, 16), bitmap(16, 16, { header: 12 }), bitmap(16, 16, { compression: 1 }), Buffer.from("no picture")]) expect(iconData(ico(png(), picture))).toBeNull();
    expect(iconData(ico())).toBeNull();
  });

  it("gives the app window no format that can hide a large or slow picture", () => {
    const svg = '<svg xmlns="http://www.w3.org/2000/svg"><filter id="f"/><use href="#a"/></svg>';
    const size = [0xff, 0xc0, 0, 11, 8, 0, 16, 0, 16, 1];
    const jpegs = [[], [0xff, 0xff], [0xff, 0x01], [0xff, 0xd0], [0xff, 0xe0, 0, 0], [0xff, 0xda, 0, 2], [0xff, 0xd9]].map((before) => Buffer.from([0xff, 0xd8, ...before, ...size, 0xff, 0xd9]));
    const webp = Buffer.alloc(30);
    webp.write("RIFF", 0);
    webp.write("WEBPVP8X", 8);
    const animated = Buffer.concat([png(), Buffer.from("\0\0\0\x08acTL", "latin1")]);
    for (const file of [Buffer.from(svg), Buffer.from("GIF89a\x10\0\x10\0\0\0", "latin1"), webp, animated, ico(animated), ...jpegs]) expect(iconData(file), file.toString("latin1")).toBeNull();
  });

  it("refuses other files, broken files and pictures that are too large", () => {
    for (const body of ["", "<!doctype html><svg></svg>", '<!DOCTYPE svg [<!ENTITY a "b">]><svg/>', "\x89PNG", "\0\0\x01\0\xff\xff"]) expect(iconData(Buffer.from(body, "latin1")), body).toBeNull();
    expect(iconData(png(20_000))).toBeNull();
    expect(iconData(Buffer.concat([png(), Buffer.alloc(ICON_MAX_BYTES)]))).toBeNull();
  });
});

describe("fetchIcon", () => {
  it("follows a redirect, and checks each address again", async () => {
    const { network, asked } = fakeNetwork(
      {
        "https://docs.test/a.png": moved("https://cdn.test/a.png"),
        "https://cdn.test/a.png": ok(png()),
        "https://docs.test/lan.png": moved("http://router.test/a.png"),
        "https://docs.test/app.png": moved("https://app.skynet.test/a.png"),
        "https://docs.test/loop.png": moved("/loop.png"),
      },
      { "router.test": ["192.168.1.1"] },
    );
    expect(await get("https://docs.test/a.png", "https://docs.test/", network)).toBe(asUrl(png()));
    asked.length = 0;
    expect(await get("https://docs.test/lan.png", "https://docs.test/", network)).toBeNull();
    expect(await get("https://docs.test/app.png", "https://docs.test/", network)).toBeNull();
    expect(asked).toEqual(["https://docs.test/lan.png", "https://docs.test/app.png"]);
    asked.length = 0;
    expect(await get("https://docs.test/loop.png", "https://docs.test/", network)).toBeNull();
    expect(asked).toHaveLength(4);
  });

  it("sends nothing to the local network, except to the page's own server", async () => {
    const { network, asked } = fakeNetwork({ "http://192.168.1.5/favicon.ico": ok(png()) }, { "both.test": ["93.184.216.34", "10.0.0.1"], "none.test": [] });
    for (const raw of ["http://192.168.1.5/favicon.ico", "http://127.0.0.1:9200/a.png", "http://[::1]/a.png", "https://both.test/a.png", "https://none.test/a.png", "file:///etc/passwd", "javascript:1", "https://ann:pw@docs.test/a.png", "http://localhost:3000/a.png"]) {
      expect(await get(raw, "https://docs.test/", network), raw).toBeNull();
    }
    expect(asked).toEqual([]);
    expect(await get("http://192.168.1.5/favicon.ico", "http://192.168.1.5/admin", network)).toBe(asUrl(png()));
  });

  it("connects to the address that it checked, and asks the name server once", async () => {
    const { network, addresses } = fakeNetwork({ "https://docs.test/a.png": moved("https://cdn.test/a.png"), "https://cdn.test/a.png": ok(png()) });
    const resolve = vi.fn().mockResolvedValueOnce(["93.184.216.34"]).mockResolvedValue(["10.0.0.1"]);
    expect(await get("https://docs.test/a.png", "https://docs.test/", { ...network, resolve })).toBe(asUrl(png()));
    // The page's own server needs no address: the page can already read it.
    expect(addresses).toEqual([null, "93.184.216.34"]);
    expect(resolve).toHaveBeenCalledTimes(1);
  });

  it("sends a pinned request to the given address, with the host's name and no cookies", async () => {
    const seen: unknown[] = [];
    const server = createServer((request, response) => {
      seen.push([request.url, request.headers.host, request.headers.cookie]);
      if (request.url === "/moved") response.writeHead(302, { location: "/a.png" }).end();
      else if (request.url !== "/slow") response.end(request.url === "/large" ? Buffer.alloc(500) : png());
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    // No name server knows this host, so only the pinned address can answer.
    const host = `icon.invalid:${(server.address() as AddressInfo).port}`;
    const ask = (path: string, signal = new AbortController().signal) => getPinned(`http://${host}${path}`, "127.0.0.1", 100, signal);
    try {
      expect(await ask("/a.png")).toEqual(ok(png()));
      expect(await ask("/moved")).toEqual(moved("/a.png"));
      await expect(ask("/large")).rejects.toThrow("too large");
      await expect(ask("/slow", AbortSignal.timeout(50))).rejects.toThrow();
      expect(seen[0]).toEqual(["/a.png", host, undefined]);
    } finally {
      server.closeAllConnections();
      server.close();
    }
  });

  it("reads an icon that is in the page, with the same checks", async () => {
    const { network, asked } = fakeNetwork({});
    expect(await get(asUrl(png()), "https://docs.test/", network)).toBe(asUrl(png()));
    for (const raw of ["data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg'/%3E", "data:text/html,<b>x</b>", "data:image/png", "data:image/svg+xml,%E0%A4%A", asUrl(png(20_000))]) expect(await get(raw, "https://docs.test/", network), raw).toBeNull();
    expect(asked).toEqual([]);
  });

  it("knows the public addresses", () => {
    for (const address of ["93.184.216.34", "2606:4700::1111"]) expect(isPublicAddress(address), address).toBe(true);
    for (const address of ["127.0.0.1", "10.1.2.3", "172.20.0.1", "192.168.0.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "::1", "fe80::1", "fd00::1", "::ffff:10.0.0.1", "no"]) expect(isPublicAddress(address), address).toBe(false);
  });
});

describe("TabIcon", () => {
  const DOCS = "https://docs.test/";
  const OTHER = "https://other.test/";
  const later = () => {
    let answer: (value: IconAnswer) => void = () => undefined;
    return { promise: new Promise<IconAnswer>((resolve) => (answer = resolve)), answer: (value: IconAnswer) => answer(value) };
  };

  it("shows the first usable icon, and changes it while the page is open", async () => {
    const { network } = fakeNetwork({ [`${DOCS}two.png`]: ok(png(16, 2)), [`${DOCS}three.png`]: ok(png(16, 3)) });
    const changed = vi.fn();
    const icon = new TabIcon(network, changed);
    icon.navigated(DOCS);
    icon.offered([`${DOCS}broken.png`, `${DOCS}two.png`]);
    await vi.waitFor(() => expect(icon.of(DOCS)).toBe(asUrl(png(16, 2))));
    icon.offered([`${DOCS}three.png`]);
    expect(icon.of(DOCS)).toBe(asUrl(png(16, 2)));
    await vi.waitFor(() => expect(icon.of(DOCS)).toBe(asUrl(png(16, 3))));
    expect(changed).toHaveBeenCalledTimes(2);
  });

  it("uses the usual address when the page gives none, once for each page", async () => {
    const { network, asked } = fakeNetwork({ [`${DOCS}favicon.ico`]: ok(png()) });
    const icon = new TabIcon(network, () => undefined);
    icon.navigated(`${DOCS}guide`);
    icon.loaded();
    await vi.waitFor(() => expect(icon.of(DOCS)).toBe(asUrl(png())));
    icon.loaded();
    expect(asked).toEqual([`${DOCS}favicon.ico`]);
  });

  it("never shows a site's icon for another site", async () => {
    const { network } = fakeNetwork({ [`${DOCS}favicon.ico`]: ok(png()) });
    const icon = new TabIcon(network, () => undefined);
    icon.navigated(DOCS);
    icon.loaded();
    await vi.waitFor(() => expect(icon.of(DOCS)).not.toBeNull());
    // The tab is on its way to the other site, before that site answers.
    expect(icon.of(OTHER)).toBeNull();
    // A reload or a link inside the site keeps the icon.
    icon.navigated(`${DOCS}guide`);
    expect(icon.of(`${DOCS}guide`)).not.toBeNull();
    icon.navigated(OTHER);
    icon.navigated(DOCS);
    expect(icon.of(DOCS)).toBeNull();
  });

  it("drops a late answer for an older page and stops its request", async () => {
    const slow = later();
    const { network, signals } = fakeNetwork({ [`${DOCS}slow.png`]: slow.promise });
    const changed = vi.fn();
    const icon = new TabIcon(network, changed);
    icon.navigated(DOCS);
    icon.offered([`${DOCS}slow.png`]);
    await vi.waitFor(() => expect(signals).toHaveLength(1));
    icon.navigated(`${DOCS}next`);
    expect(signals[0]?.aborted).toBe(true);
    slow.answer(ok(png()));
    await new Promise((resolve) => setTimeout(resolve, 5));
    expect(icon.of(DOCS)).toBeNull();
    expect(changed).not.toHaveBeenCalled();
  });

  it("clears the icon when the page does not load, and when the site has none", async () => {
    const answers: Record<string, IconAnswer> = { [`${DOCS}favicon.ico`]: ok(png()) };
    const { network, asked } = fakeNetwork(answers);
    const icon = new TabIcon(network, () => undefined);
    icon.navigated(DOCS);
    icon.loaded();
    await vi.waitFor(() => expect(icon.of(DOCS)).not.toBeNull());
    delete answers[`${DOCS}favicon.ico`];
    icon.navigated(DOCS);
    icon.loaded();
    await vi.waitFor(() => expect(icon.of(DOCS)).toBeNull());
    asked.length = 0;
    icon.failed();
    icon.loaded();
    icon.navigated("about:blank");
    icon.loaded();
    expect(asked).toEqual([]);
  });
});
