import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import * as esbuild from "esbuild";
import { expect, it } from "vitest";
import { dbusNextPatch, patchDbusNext } from "../scripts/dbus-next-patch.mjs";

const folder = path.dirname(createRequire(import.meta.url).resolve("dbus-next/lib/bus"));
const source = (name: string) => fs.readFileSync(path.join(folder, name), "utf8");

it("takes the native socket and the error without a handler out of dbus-next", () => {
  const connection = patchDbusNext("connection.js", source("connection.js"));
  expect(connection).not.toContain("usocket");
  expect(connection).toContain("return net.createConnection('\\u0000' + params.abstract);");
  expect(connection).toContain("return net.createConnection(params.path);");
  const bus = patchDbusNext("bus.js", source("bus.js"));
  expect(bus).toContain("this.emit('error', err);");
  expect(bus).not.toContain("throw new Error(err)");
});

it("stops the build when dbus-next has other code", () => {
  expect(() => patchDbusNext("bus.js", "class MessageBus {}")).toThrow("dbus-next changed");
  expect(() => patchDbusNext("connection.js", patchDbusNext("connection.js", source("connection.js")))).toThrow("dbus-next changed");
});

it("puts the changed files in the bundle of the app", async () => {
  const { outputFiles } = await esbuild.build({ stdin: { contents: 'require("dbus-next")', resolveDir: folder }, bundle: true, write: false, platform: "node", plugins: [dbusNextPatch] });
  const text = outputFiles[0]!.text;
  expect(text).toContain("createConnection(params.path)");
  expect(text).not.toMatch(/require\(["']usocket["']\)|USocket/);
});
