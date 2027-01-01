/** A small session bus on a socket, which speaks the real protocol with the real dbus-next of the app. */
import fs from "node:fs";
import { createRequire } from "node:module";
import net from "node:net";
import { PassThrough } from "node:stream";
import path from "node:path";

const require = createRequire(import.meta.url);
const { unmarshalMessages } = require("dbus-next/lib/message") as {
  unmarshalMessages: (stream: NodeJS.ReadableStream, run: (message: FakeMessage) => void, options: object) => void;
};
const { messageToJsFmt, marshallMessage } = require("dbus-next/lib/marshall-compat") as {
  messageToJsFmt: (message: FakeMessage) => FakeMessage;
  marshallMessage: (message: object) => [data: Buffer, fds: number[]];
};
const marshall = (message: object) => marshallMessage(message)[0];

export interface FakeMessage {
  type: number;
  serial: number;
  destination: string;
  path: string;
  interface: string;
  member: string;
  body: unknown[];
}
export interface FakeReply {
  type: number;
  errorName?: string;
}
export type FakeAnswer = { signature: string; body: unknown[] } | { error: string } | null;

export interface FakeBus {
  address: string;
  calls: FakeMessage[];
  /** How many connections are open now. */
  open: () => number;
  signal: (from: string, path: string, iface: string, member: string, signature: string, body: unknown[]) => void;
  /** Call a method of the app, and wait for its reply. */
  call: (path: string, iface: string, member: string, signature?: string, body?: unknown[]) => Promise<FakeReply>;
  /** Send a signal without its name, then end. dbus-next reports that as an error, and says nothing about a clean end. */
  drop: () => void;
  close: () => Promise<void>;
}

/** Start the bus. `answer` gives the reply to each call; null gives no reply at all. */
export async function startFakeBus(folder: string, answer: (message: FakeMessage) => FakeAnswer | undefined): Promise<FakeBus> {
  const sockets = new Set<net.Socket>();
  const calls: FakeMessage[] = [];
  const waiting = new Map<number, (reply: FakeReply) => void>();
  let serial = 1;
  const server = net.createServer((socket) => {
    sockets.add(socket);
    socket.on("close", () => sockets.delete(socket));
    socket.on("error", () => {});
    const messages = new PassThrough();
    const name = `:1.${sockets.size}`;
    let login = "";
    let begun = false;
    socket.on("data", (chunk: Buffer) => {
      if (begun) return void messages.write(chunk);
      login += chunk.toString("latin1");
      if (login.includes("AUTH EXTERNAL") && !login.includes("BEGIN") && login.endsWith("\r\n")) socket.write("OK 0123456789abcdef0123456789abcdef\r\n");
      const end = login.indexOf("BEGIN\r\n");
      if (end < 0) return;
      begun = true;
      messages.write(Buffer.from(login.slice(end + 7), "latin1"));
    });
    unmarshalMessages(messages, (raw) => {
      const message = messageToJsFmt(raw);
      if (raw.type !== 1) return void waiting.get(Number((message as unknown as { replySerial: number }).replySerial))?.(message as unknown as FakeReply);
      calls.push(message);
      const standard = message.member === "Hello" ? { signature: "s", body: [name] } : ["AddMatch", "RemoveMatch"].includes(message.member) ? { signature: "", body: [] } : undefined;
      const reply = standard ?? answer(message);
      if (reply === null) return;
      const head = { serial: serial++, replySerial: message.serial, destination: name, sender: message.destination, flags: 1 };
      if (reply === undefined || "error" in reply) {
        const error = reply?.error ?? "org.freedesktop.DBus.Error.ServiceUnknown";
        socket.write(marshall({ ...head, type: 3, errorName: error, signature: "s", body: ["a fake error"] }));
      } else socket.write(marshall({ ...head, type: 2, ...(reply.signature && { signature: reply.signature, body: reply.body }) }));
    }, {});
  });
  const file = path.join(folder, "bus");
  await new Promise<void>((resolve) => server.listen(file, resolve));
  return {
    address: `unix:path=${file}`,
    calls,
    open: () => sockets.size,
    signal: (sender, objectPath, iface, member, signature, body) => {
      for (const socket of sockets) socket.write(marshall({ type: 4, serial: serial++, flags: 1, sender, path: objectPath, interface: iface, member, signature, body }));
    },
    call: (objectPath, iface, member, signature = "", body = []) =>
      new Promise((resolve) => {
        const number = serial++;
        waiting.set(number, resolve);
        for (const socket of sockets) socket.write(marshall({ type: 1, serial: number, flags: 0, sender: ":1.99", destination: ":1.1", path: objectPath, interface: iface, member, ...(signature && { signature, body }) }));
      }),
    drop: () => sockets.forEach((socket) => socket.end(marshall({ type: 4, serial: serial++, flags: 1, sender: ":1.99", path: "/" }))),
    close: async () => {
      sockets.forEach((socket) => socket.destroy());
      await new Promise<void>((resolve) => server.close(() => resolve()));
      fs.rmSync(file, { force: true });
    },
  };
}
