import { beforeEach, expect, it, vi } from "vitest";

const fake = vi.hoisted(() => ({ api: null as any, send: vi.fn(), answer: null as any }));
vi.mock("electron", () => ({
  contextBridge: { exposeInMainWorld: (name: string, api: unknown) => name === "skynetInterface" && (fake.api = api) },
  ipcRenderer: { send: fake.send, on: (_channel: string, run: (event: unknown, answer: unknown) => void) => (fake.answer = (value: unknown) => run({}, value)) },
}));
import "../src/preload/interface";

const lastId = () => fake.send.mock.lastCall![1].id as number;
beforeEach(() => fake.send.mockClear());

it("gives the answer or the error of a call", async () => {
  const good = fake.api.call("threads", "list", 1);
  expect(fake.send).toHaveBeenCalledWith("interface-page:ask", { id: lastId(), op: "call", args: ["threads", "list", 1] });
  fake.answer({ id: lastId(), type: "result", value: "a" });
  await expect(good).resolves.toBe("a");
  const bad = fake.api.startTurn({});
  fake.answer({ id: lastId(), type: "error", value: { code: "refused" } });
  await expect(bad).rejects.toEqual({ code: "refused" });
});

it("follows a watch until it stops", () => {
  const values: unknown[] = [];
  const errors: unknown[] = [];
  const stop = fake.api.watch("threads", "watch", [], (value: unknown) => values.push(value), (error: unknown) => errors.push(error));
  const id = lastId();
  fake.answer({ id, type: "value", value: 1 });
  fake.answer({ id, type: "error", value: "lost" });
  fake.answer({ id, type: "value", value: 2 });
  stop();
  stop();
  fake.answer({ id, type: "value", value: 3 });
  expect([values, errors]).toEqual([[1, 2], ["lost"]]);
  expect(fake.send.mock.calls.filter(([, ask]) => ask.op === "stop")).toEqual([["interface-page:ask", { id: 0, op: "stop", args: [id] }]]);
});

it("writes to a session and gives its end", () => {
  const events: unknown[] = [];
  const session = fake.api.session("terminal", "open", [], (event: unknown) => events.push(event));
  const id = lastId();
  void session.write("ls");
  expect(fake.send.mock.lastCall![1]).toMatchObject({ op: "act", args: [id, "write", "ls"] });
  fake.answer({ id, type: "value", value: "out" });
  fake.answer({ id, type: "end", value: null });
  expect(events).toEqual([{ type: "value", value: "out" }, { type: "end", error: null }]);
});
