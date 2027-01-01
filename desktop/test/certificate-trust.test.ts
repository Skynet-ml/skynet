import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const fake = vi.hoisted(() => ({
  listeners: [] as ((...args: any[]) => void)[],
  box: vi.fn(async (_options: any): Promise<{ response: number }> => ({ response: 1 })),
  errorBox: vi.fn(),
}));
vi.mock("electron", () => ({
  app: { on: (_name: string, run: (...args: any[]) => void) => fake.listeners.push(run) },
  dialog: { showMessageBox: (...args: any[]) => fake.box(args.at(-1)), showErrorBox: fake.errorBox },
}));

import { askForCertificates, forgetCertificates, setCertificateTexts } from "../src/main/certificate-trust";

const TEXTS = {
  title: "{host} has a bad certificate",
  authority: "No authority",
  name: "Other address",
  date: "Expired",
  issuedTo: "To: {name}",
  issuedBy: "By: {name}",
  valid: "{start} to {end}",
  fingerprint: "Print {fingerprint}",
  advice: "Profile advice",
  adviceInterface: "Interface advice",
  trust: "Trust",
  cancel: "Cancel",
  failedTitle: "Failed {host}",
  failed: "Not saved",
};
let dir: string;
let file: string;
let ses: any;
let page: any;

const pageOf = (session: unknown) => Object.assign(new EventEmitter(), { session, isDestroyed: () => false });
const add = (session: unknown, to: string | null = file) => askForCertificates(session as never, { file: to, advice: "advice", window: () => null });
/** A page meets a bad certificate, as Electron reports it. Null keeps Electron's block. */
const meet = (options: { url?: string; error?: string; fingerprint?: string; main?: boolean; contents?: unknown; subject?: string } = {}) => {
  const event = { preventDefault: vi.fn() };
  const certificate = { fingerprint: options.fingerprint ?? "sha256/one", subjectName: options.subject ?? "dev", issuerName: "me", validStart: 0, validExpiry: 86_400 };
  return new Promise<boolean | null>((resolve) => {
    fake.listeners[0]!(event, options.contents ?? page, options.url ?? "https://dev.test:8443/a", options.error ?? "net::ERR_CERT_AUTHORITY_INVALID", certificate, resolve, options.main ?? true);
    if (!event.preventDefault.mock.calls.length) resolve(null);
  });
};

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "certificates-"));
  file = path.join(dir, "new", "one.json");
  ses = { closeAllConnections: vi.fn(async () => {}) };
  page = pageOf(ses);
  fake.box.mockReset().mockResolvedValue({ response: 1 });
  fake.errorBox.mockClear();
  setCertificateTexts(TEXTS);
  add(ses);
});
afterEach(() => fs.rmSync(dir, { recursive: true, force: true }));

it("blocks when the user cancels, and Cancel is the default", async () => {
  expect(await meet()).toBe(false);
  expect(fake.box.mock.calls[0]![0]).toMatchObject({ buttons: ["Trust", "Cancel"], defaultId: 1, cancelId: 1 });
  expect(fs.existsSync(file)).toBe(false);
});

it("blocks without a question when the texts are missing", async () => {
  setCertificateTexts({ ...TEXTS, cancel: "" });
  expect(await meet()).toBe(false);
  expect(fake.box).not.toHaveBeenCalled();
});

it("remembers only this address, certificate and error, also after a restart", async () => {
  fake.box.mockResolvedValue({ response: 0 });
  expect(await meet()).toBe(true);
  fake.box.mockClear().mockResolvedValue({ response: 1 });
  const again = { closeAllConnections: vi.fn() };
  add(again);
  for (const contents of [page, pageOf(again)]) {
    expect(await meet({ contents })).toBe(true);
    expect(await meet({ contents, url: "wss://dev.test:8443/socket", main: false })).toBe(true);
    expect(fake.box).not.toHaveBeenCalled();
    expect(await meet({ contents, url: "https://dev.test/" })).toBe(false);
    expect(await meet({ contents, fingerprint: "sha256/two" })).toBe(false);
    expect(await meet({ contents, error: "net::ERR_CERT_DATE_INVALID" })).toBe(false);
    expect(fake.box).toHaveBeenCalledTimes(3);
    fake.box.mockClear();
  }
});

it("never asks for a part of a page, another error or an unknown session", async () => {
  expect(await meet({ main: false })).toBe(false);
  expect(await meet({ error: "net::ERR_CERT_REVOKED" })).toBeNull();
  expect(await meet({ contents: pageOf({}) })).toBeNull();
  expect(fake.box).not.toHaveBeenCalled();
});

it("shows one question at a time, and the same page waits for it", async () => {
  let answer: (value: { response: number }) => void = () => {};
  fake.box.mockImplementation(() => new Promise((resolve) => (answer = resolve)));
  const first = meet();
  const same = meet();
  expect(await meet({ url: "https://other.test/" })).toBe(false);
  answer({ response: 0 });
  expect(await Promise.all([first, same])).toEqual([true, true]);
  expect(fake.box).toHaveBeenCalledOnce();
});

it("ignores a yes after the page went on, or after a clear", async () => {
  fake.box.mockImplementation(async () => {
    page.emit("did-start-navigation", { isMainFrame: true, isSameDocument: false });
    return { response: 0 };
  });
  expect(await meet()).toBe(false);
  fake.box.mockImplementation(async () => {
    await forgetCertificates(ses);
    return { response: 0 };
  });
  expect(await meet()).toBe(false);
  expect(fs.existsSync(file)).toBe(false);
});

it("forgets the certificates and the open connections with the cookies", async () => {
  fake.box.mockResolvedValue({ response: 0 });
  await meet();
  await forgetCertificates(ses);
  expect(fs.existsSync(file)).toBe(false);
  expect(ses.closeAllConnections).toHaveBeenCalledOnce();
  fake.box.mockResolvedValue({ response: 1 });
  expect(await meet()).toBe(false);
});

it("closes the open connections also when the saved file cannot be removed", async () => {
  fake.box.mockResolvedValue({ response: 0 });
  await meet();
  const remove = vi.spyOn(fs, "rmSync").mockImplementationOnce(() => {
    throw new Error("EPERM");
  });
  await expect(forgetCertificates(ses)).rejects.toThrow("EPERM");
  remove.mockRestore();
  expect(ses.closeAllConnections).toHaveBeenCalledOnce();
  fake.box.mockResolvedValue({ response: 1 });
  expect(await meet()).toBe(false);
});

it("keeps the page blocked when the approval cannot be saved", async () => {
  fs.writeFileSync(path.join(dir, "new"), "a file, not a folder");
  fake.box.mockResolvedValue({ response: 0 });
  expect(await meet()).toBe(false);
  expect(fake.errorBox).toHaveBeenCalledOnce();
});

it("shows the server's names on one line, short and without direction marks", async () => {
  await meet({ subject: `safe\n\u202Eevil ${"x".repeat(300)}` });
  const { detail, message } = fake.box.mock.calls[0]![0];
  const line = detail.split("\n").find((one: string) => one.startsWith("To:"));
  expect(line).toContain("safe evil");
  expect(line).not.toContain("\u202E");
  expect(line.length).toBeLessThan(140);
  expect(message).toContain("dev.test:8443");
  expect(detail).toContain("Profile advice");
});
