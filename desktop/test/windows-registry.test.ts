import fs from "node:fs";
import path from "node:path";
import { DataType } from "ffi-rs";
import { expect, it, vi } from "vitest";
import { machineKeys } from "../src/main/windows-registry";

type Ffi = typeof import("ffi-rs");
type Value = { name: string; type: number; data: Buffer };
type Key = { values?: Value[]; subkeys?: string[]; openCode?: number; /** The code after the last value. */ valuesEnd?: number; /** The code after the last subkey. */ subkeysEnd?: number };

const KEY = "SOFTWARE\\Policies\\T3Tools\\T3Code";
const HANDLE = 0x1_0000_0abcn;
const utf16 = (text: string) => Buffer.from(text, "utf16le");
const dword = (value: number) => {
  const data = Buffer.alloc(4);
  data.writeUInt32LE(value);
  return data;
};

/** A fake `advapi32.dll`. It fills the buffers as Windows does, and no code of Windows runs. */
function advapi(keys: Record<string, Key>) {
  const calls: { name: string; args: unknown[] }[] = [];
  let current: Key = {};
  const putName = (name: string, out: Buffer, chars: Buffer) => {
    expect(out.length).toBeGreaterThanOrEqual(chars.readUInt32LE() * 2);
    utf16(`${name}\0`).copy(out);
    chars.writeUInt32LE(name.length);
  };
  const functions: Record<string, (...args: never[]) => number> = {
    RegOpenKeyExW: (_root: bigint, subkey: string, _options: number, _access: number, handle: Buffer) => {
      const found = keys[subkey];
      if (!found) return 2;
      if (found.openCode) return found.openCode;
      current = found;
      handle.writeBigInt64LE(HANDLE);
      return 0;
    },
    RegEnumValueW: (_key: bigint, index: number, name: Buffer, chars: Buffer, _reserved: bigint, type: Buffer, data: Buffer, bytes: Buffer) => {
      const value = current.values?.[index];
      if (!value) return current.valuesEnd ?? 259;
      const room = bytes.readUInt32LE();
      expect(data.length).toBe(room);
      bytes.writeUInt32LE(value.data.length);
      if (value.data.length > room) return 234;
      putName(value.name, name, chars);
      type.writeUInt32LE(value.type);
      value.data.copy(data);
      return 0;
    },
    RegEnumKeyExW: (_key: bigint, index: number, name: Buffer, chars: Buffer) => {
      const subkey = current.subkeys?.[index];
      if (subkey === undefined) return current.subkeysEnd ?? 259;
      putName(subkey, name, chars);
      return 0;
    },
    RegCloseKey: () => 0,
  };
  const open = vi.fn();
  const load = ({ funcName, paramsType, paramsValue }: { funcName: string; paramsType: unknown[]; paramsValue: unknown[] }) => {
    expect(paramsType).toHaveLength(paramsValue.length);
    calls.push({ name: funcName, args: paramsValue });
    return functions[funcName]!(...(paramsValue as never[]));
  };
  const loadFfi = vi.fn(async () => ({ DataType, open, load }) as unknown as Ffi);
  return { read: machineKeys(loadFfi, "x64"), loadFfi, open, calls, closed: () => calls.filter(({ name }) => name === "RegCloseKey").map(({ args }) => args[0]) };
}

it("says that a key is missing only when Windows says so", async () => {
  const { read, open, calls, closed, loadFfi } = advapi({});
  expect(await read(KEY)).toBeUndefined();
  expect(await read(KEY)).toBeUndefined();
  expect(loadFfi).toHaveBeenCalledOnce();
  expect(open).toHaveBeenCalledWith(expect.objectContaining({ path: "advapi32.dll" }));
  // HKEY_LOCAL_MACHINE, read only, in the 64-bit view.
  expect(calls[0]!.args.slice(0, 4)).toEqual([-0x7ffffffen, KEY, 0, 0x20019 | 0x100]);
  expect(closed()).toEqual([]);
});

it("reads texts in UTF-16, numbers, other types and subkeys", async () => {
  const { read, closed } = advapi({
    [KEY]: {
      values: [
        { name: "Organization", type: 1, data: utf16("Société Żółć שלום\0") },
        { name: "הגדרה", type: 1, data: utf16("no end mark") },
        { name: "SupportUrl", type: 1, data: Buffer.alloc(0) },
        { name: "Connect", type: 4, data: dword(1) },
        { name: "Large", type: 4, data: dword(0xffffffff) },
        { name: "Short", type: 4, data: Buffer.from([1]) },
        { name: "Settings", type: 2, data: utf16("%PATH%\0") },
      ],
      subkeys: ["Clients", "Ünïcode"],
    },
  });
  expect(await read(KEY)).toEqual({
    values: [
      { name: "Organization", type: "REG_SZ", data: "Société Żółć שלום" },
      { name: "הגדרה", type: "REG_SZ", data: "no end mark" },
      { name: "SupportUrl", type: "REG_SZ", data: "" },
      { name: "Connect", type: "REG_DWORD", data: 1 },
      { name: "Large", type: "REG_DWORD", data: 0xffffffff },
      { name: "Short", type: "other" },
      { name: "Settings", type: "other" },
    ],
    subkeys: ["Clients", "Ünïcode"],
  });
  expect(closed()).toEqual([HANDLE]);
});

it("reads a value that is larger than the first buffer", async () => {
  const text = "é".repeat(100_000);
  const { read, calls } = advapi({ [KEY]: { values: [{ name: "Policy", type: 1, data: utf16(`${text}\0`) }] } });
  expect(await read(KEY)).toEqual({ values: [{ name: "Policy", type: "REG_SZ", data: text }], subkeys: [] });
  expect(calls.filter(({ name }) => name === "RegEnumValueW").map(({ args }) => args[1])).toEqual([0, 0, 1]);
});

it.each<[string, Key, bigint[]]>([
  ["the key", { openCode: 5 }, []],
  ["a value", { values: [{ name: "Organization", type: 1, data: utf16("x\0") }], valuesEnd: 5 }, [HANDLE]],
  ["a subkey", { subkeys: ["Clients"], subkeysEnd: 5 }, [HANDLE]],
])("fails when Windows denies the read of %s, and closes the key", async (_name, key, handles) => {
  const { read, closed } = advapi({ [KEY]: key });
  await expect(read(KEY)).rejects.toThrow("Windows error 5");
  expect(closed()).toEqual(handles);
});

it("fails when the native library does not load, and on a 32-bit system", async () => {
  await expect(machineKeys(() => Promise.reject(new Error("no native file")), "x64")(KEY)).rejects.toThrow("no native file");
  const loadFfi = vi.fn();
  await expect(machineKeys(loadFfi, "ia32")(KEY)).rejects.toThrow("ia32");
  expect(loadFfi).not.toHaveBeenCalled();
});

it("is only in the Windows package, with its native file outside the archive", () => {
  const desktop = path.join(__dirname, "..");
  const config = fs.readFileSync(path.join(desktop, "electron-builder.yml"), "utf8");
  const section = (name: string) => new RegExp(`^${name}:\\n((?: .*\\n)+)`, "m").exec(config)?.[1] ?? "";
  for (const other of ["mac", "linux"]) expect(section(other)).toContain('files:\n    - "!node_modules/ffi-rs/**"\n    - "!node_modules/@yuuang/**"\n');
  expect(section("win")).toContain('asarUnpack:\n    - "node_modules/@yuuang/**"\n');
  expect(section("win")).not.toContain("files:");
  // In the bundle, its `require` of the native package would not find the file.
  expect(fs.readFileSync(path.join(desktop, "scripts", "bundle-resources.mjs"), "utf8")).toContain('external: ["electron", "electron-updater", "ffi-rs"]');
});
