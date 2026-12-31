import assert from "node:assert/strict";
import { test } from "node:test";

import { devicesInUse, lastOpened } from "./agent-device.ts";

const open = (id: string, status = "done") => ({
  tool: "device_open",
  status,
  payload: { arguments: { deviceId: id }, result: { device: { id } } },
});
const close = (id: string) => ({ tool: "device_close", status: "done", payload: { arguments: { deviceId: id } } });
const command = (line: string, status: string) => ({ tool: "bash", status, payload: { arguments: { command: line } } });

void test("a device is in use from its open to its close", () => {
  assert.deepEqual(devicesInUse([open("A")]), ["A"]);
  assert.deepEqual(devicesInUse([open("A"), open("B"), close("A")]), ["B"]);
});

void test("a command uses a device only while it runs", () => {
  assert.deepEqual(devicesInUse([command("agent-device --platform ios --udid A tap 1 2", "running")]), ["A"]);
  assert.deepEqual(devicesInUse([command("agent-device --platform ios --udid A tap 1 2", "done")]), []);
});

void test("the last opened device is one that finished to open and is not closed", () => {
  assert.equal(lastOpened([open("A"), open("B", "running")]), "A");
  assert.equal(lastOpened([open("A"), close("A")]), null);
  assert.equal(lastOpened([]), null);
});
