import { EventEmitter } from "node:events";
import { beforeEach, expect, it, vi } from "vitest";

type Done = (err: Error | null, stdout: string) => void;
const fake = vi.hoisted(() => ({
  calls: [] as Array<{ program: string; args: string[] }>,
  answer: "" as string | Error,
  child: null as unknown,
}));

vi.mock("node:child_process", async (original) => ({
  ...(await original<typeof import("node:child_process")>()),
  execFile: (program: string, args: string[], _options: unknown, done: Done) => {
    fake.calls.push({ program, args });
    if (typeof fake.answer === "string") done(null, fake.answer);
    else done(fake.answer, "");
  },
  spawn: (program: string, args: string[]) => {
    fake.calls.push({ program, args });
    return fake.child;
  },
}));

import { listScreenWindows, powershellArgs, readWindowText, watchBothShifts } from "../src/main/capture-windows-win32";

beforeEach(() => {
  fake.calls.length = 0;
});

it("lists the windows with PowerShell of the system, and drops helper windows", async () => {
  const bounds = { x: 0, y: 0, width: 800, height: 600 };
  fake.answer = `${JSON.stringify({ front: 5, windows: [{ id: 70, pid: 5, app: "Notepad", title: "Plan", bounds }, { id: 71, pid: 5, app: "Notepad", title: "", bounds }] })}\r\n`;
  expect(await listScreenWindows()).toEqual({ front: 5, windows: [{ id: 70, pid: 5, app: "Notepad", title: "Plan", bounds }] });
  expect(fake.calls[0]!.program).toMatch(/\\System32\\WindowsPowerShell\\v1\.0\\powershell\.exe$/);
});

it("says nothing of the script when it fails", async () => {
  fake.answer = new Error("Command failed: powershell.exe Add-Type");
  await expect(listScreenWindows()).rejects.toThrow(/^Windows gave no answer about its windows$/);
});

it("reads the text of the window with that handle, and places its elements in the picture", async () => {
  const button = { role: "Button", title: "Save", value: "", description: "", frame: "x:300 y:200 w:100 h:50", children: [] };
  fake.answer = JSON.stringify({ root: { role: "Window", title: "Plan", value: "", description: "", frame: "x:100 y:100 w:800 h:400", children: [button] }, truncated: false });
  const read = await readWindowText({ id: 70 }, { bounds: { x: 100, y: 100, width: 800, height: 400 }, imageSize: { width: 400, height: 200 } });
  expect(read?.text).toBe("Plan\nSave");
  expect(read?.tree?.root.children).toEqual([{ role: "button", name: "Save", bounds: { x: 100, y: 50, width: 50, height: 25 }, children: [] }]);
  const script = fake.calls[0]!.args.at(-1)!;
  expect(script).toContain("[SkynetText]::Read(70)");
  expect(script).toContain("if (about.IsPassword) continue;");
});

it("keeps a quote of the code inside its text", () => {
  expect(powershellArgs("char c = 'x';", [], "[A]::B()").at(-1)).toContain("-TypeDefinition 'char c = ''x'';'; [A]::B()");
});

it("tells each press of both Shift keys, ends the helper on stop, and says when it is lost", async () => {
  const start = () => (fake.child = Object.assign(new EventEmitter(), { stderr: new EventEmitter(), stdin: new EventEmitter(), kill: vi.fn() })) as EventEmitter & { stderr: EventEmitter; kill: ReturnType<typeof vi.fn> };
  const [press, lost] = [vi.fn(), vi.fn()];
  const first = start();
  const watching = watchBothShifts(press, lost);
  first.stderr.emit("data", Buffer.from("#< CLIXML\r\nready\r\ntrig"));
  const script = fake.calls[0]!.args.at(-1)!;
  // Raw Input sees each typed key. Only the two Shift keys are polled, as in T3.
  expect(script).toContain("RegisterRawInputDevices(keyboard, 1,");
  expect([...script.matchAll(/GetAsyncKeyState\((0x\w+)\)/g)].map(([, key]) => key)).toEqual(["0xA0", "0xA1"]);
  // A Windows key with the Shift keys is not typing, as in T3.
  expect(script).toMatch(/Modifiers = new HashSet<int> \{[^}]*0x5B, 0x5C \}/);
  const stop = await watching;
  first.stderr.emit("data", Buffer.from("ger\r\n"));
  expect(press).toHaveBeenCalledTimes(1);
  first.emit("exit");
  expect(lost).toHaveBeenCalledTimes(1);
  stop();

  const second = start();
  const refused = watchBothShifts(press, lost);
  second.emit("exit");
  await expect(refused).rejects.toThrow("did not start");
  expect(second.kill).toHaveBeenCalled();
});
