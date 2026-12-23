import { describe, expect, it, vi } from "vitest";

import { fetchIcon, ICON_MAX_BYTES, type IconAnswer, iconData, type IconNetwork, isPublicAddress, TabIcon } from "../src/main/agent-browser-icon";

function png(side = 16, mark = 0): Buffer {
  const data = Buffer.alloc(40);
  Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]).copy(data);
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
  const network: IconNetwork = {
    get: async (url, _limit, signal) => {
      asked.push(url);
      signals.push(signal);
      return answers[url] ?? { status: 404, location: null, body: Buffer.alloc(0) };
    },
    resolve: async (host) => hosts[host] ?? ["93.184.216.34"],
    blockedOrigins: () => ["https://app.skynet.test", "http://localhost:3000"],
  };
  return { network, asked, signals };
}
const get = (raw: string, page: string, network: IconNetwork) => fetchIcon(raw, page, network, new AbortController().signal);

describe("iconData", () => {
  it("reads the type from the bytes", () => {
    const gif = Buffer.from("GIF89a\x10\0\x10\0\0\0", "latin1");
    const jpeg = Buffer.from([0xff, 0xd8, 0xff, 0xe0, 0, 4, 0, 0, 0xff, 0xc0, 0, 11, 8, 0, 16, 0, 16, 1]);
    const webp = Buffer.alloc(30);
    webp.write("RIFF", 0);
    webp.write("WEBPVP8X", 8);
    webp[24] = webp[27] = 31;
    const ico = Buffer.alloc(22);
    ico.writeUInt16LE(1, 2);
    ico.writeUInt16LE(1, 4);
    ico.writeUInt32LE(22, 18);
    expect(iconData(png())).toBe(asUrl(png()));
    expect(iconData(gif)).toBe(asUrl(gif, "image/gif"));
    expect(iconData(jpeg)).toBe(asUrl(jpeg, "image/jpeg"));
    expect(iconData(webp)).toBe(asUrl(webp, "image/webp"));
    expect(iconData(Buffer.concat([ico, png(48)]))).toMatch(/^data:image\/x-icon;base64,/);
    expect(iconData(Buffer.concat([ico, png(9000)]))).toBeNull();
    expect(iconData(Buffer.from('<?xml version="1.0"?>\n<!-- logo --><svg xmlns="http://www.w3.org/2000/svg"/>'))).toMatch(/^data:image\/svg\+xml;base64,/);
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

  it("reads an icon that is in the page, with the same checks", async () => {
    const { network, asked } = fakeNetwork({});
    expect(await get(asUrl(png()), "https://docs.test/", network)).toBe(asUrl(png()));
    expect(await get("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg'/%3E", "https://docs.test/", network)).toMatch(/^data:image\/svg\+xml;base64,/);
    for (const raw of ["data:text/html,<b>x</b>", "data:image/png", "data:image/svg+xml,%E0%A4%A", asUrl(png(20_000))]) expect(await get(raw, "https://docs.test/", network), raw).toBeNull();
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
