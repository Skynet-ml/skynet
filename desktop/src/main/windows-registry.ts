/** A value of the registry. Each type that no policy uses, also REG_EXPAND_SZ, is `other`. */
export type RegistryValue = { name: string; type: "REG_SZ"; data: string } | { name: string; type: "REG_DWORD"; data: number } | { name: string; type: "other" };
export interface RegistryKey {
  values: RegistryValue[];
  subkeys: string[];
}

// (HKEY)(LONG)0x80000002, with its sign in 64 bits.
const HKEY_LOCAL_MACHINE = -0x7ffffffen;
const KEY_READ = 0x20019;
const KEY_WOW64_64KEY = 0x100;
const REG_SZ = 1;
const REG_DWORD = 4;
const ERROR_FILE_NOT_FOUND = 2;
const ERROR_MORE_DATA = 234;
const ERROR_NO_MORE_ITEMS = 259;
// The name of a value or a key has at most 16,383 characters.
const MAX_NAME_CHARS = 16_384;

type Ffi = typeof import("ffi-rs");

async function loadApi(loadFfi: () => Promise<Ffi>, arch: string) {
  // The handles and the null pointers below have 64 bits.
  if (arch !== "x64" && arch !== "arm64") throw new Error(`no registry access on ${arch}`);
  const { DataType, load, open } = await loadFfi();
  open({ library: "advapi32", path: "advapi32.dll" });
  const call = (funcName: string, paramsType: number[], paramsValue: unknown[]) =>
    load({ library: "advapi32", funcName, retType: DataType.I32, paramsType, paramsValue } as Parameters<typeof load>[0]) as number;
  const { BigInt: Handle, U32, U8Array: Out, WString } = DataType;
  return {
    open: (subkey: string, handle: Buffer) => call("RegOpenKeyExW", [Handle, WString, U32, U32, Out], [HKEY_LOCAL_MACHINE, subkey, 0, KEY_READ | KEY_WOW64_64KEY, handle]),
    enumValue: (key: bigint, index: number, name: Buffer, nameChars: Buffer, type: Buffer, data: Buffer, dataBytes: Buffer) =>
      call("RegEnumValueW", [Handle, U32, Out, Out, Handle, Out, Out, Out], [key, index, name, nameChars, 0n, type, data, dataBytes]),
    enumKey: (key: bigint, index: number, name: Buffer, nameChars: Buffer) =>
      call("RegEnumKeyExW", [Handle, U32, Out, Out, Handle, Handle, Handle, Handle], [key, index, name, nameChars, 0n, 0n, 0n, 0n]),
    close: (key: bigint) => call("RegCloseKey", [Handle], [key]),
  };
}

function readKey(api: Awaited<ReturnType<typeof loadApi>>, subkey: string): RegistryKey | undefined {
  const check = (code: number) => {
    if (code !== 0) throw new Error(`the registry cannot be read (Windows error ${code})`);
  };
  const handle = Buffer.alloc(8);
  const opened = api.open(subkey, handle);
  if (opened === ERROR_FILE_NOT_FOUND) return undefined;
  check(opened);
  const key = handle.readBigInt64LE();
  try {
    const name = Buffer.alloc(MAX_NAME_CHARS * 2);
    const chars = Buffer.alloc(4);
    const nameText = () => name.subarray(0, chars.readUInt32LE() * 2).toString("utf16le");
    const values: RegistryValue[] = [];
    for (let index = 0; ; index++) {
      let data = Buffer.alloc(64 * 1024);
      const type = Buffer.alloc(4);
      const bytes = Buffer.alloc(4);
      const attempt = () => {
        chars.writeUInt32LE(MAX_NAME_CHARS);
        bytes.writeUInt32LE(data.length);
        return api.enumValue(key, index, name, chars, type, data, bytes);
      };
      let code = attempt();
      if (code === ERROR_MORE_DATA) {
        // Windows gave the size that it needs.
        data = Buffer.alloc(bytes.readUInt32LE());
        code = attempt();
      }
      if (code === ERROR_NO_MORE_ITEMS) break;
      check(code);
      const stored = data.subarray(0, bytes.readUInt32LE());
      const kind = type.readUInt32LE();
      if (kind === REG_SZ) values.push({ name: nameText(), type: "REG_SZ", data: stored.toString("utf16le").replace(/\0+$/, "") });
      else if (kind === REG_DWORD && stored.length === 4) values.push({ name: nameText(), type: "REG_DWORD", data: stored.readUInt32LE() });
      else values.push({ name: nameText(), type: "other" });
    }
    const subkeys: string[] = [];
    for (let index = 0; ; index++) {
      chars.writeUInt32LE(MAX_NAME_CHARS);
      const code = api.enumKey(key, index, name, chars);
      if (code === ERROR_NO_MORE_ITEMS) break;
      check(code);
      subkeys.push(nameText());
    }
    return { values, subkeys };
  } finally {
    api.close(key);
  }
}

/**
 * Reads a key below HKEY_LOCAL_MACHINE, in the 64-bit view: undefined only when it does not exist, and an error for
 * each failed read. It asks Windows in this process, as T3 does (MIT, `managedPolicyFile.ts`), because an
 * administrator can block programs such as `reg.exe`.
 */
export function machineKeys(loadFfi: () => Promise<Ffi>, arch: string = process.arch): (subkey: string) => Promise<RegistryKey | undefined> {
  let api: ReturnType<typeof loadApi> | undefined;
  return async (subkey) => readKey(await (api ??= loadApi(loadFfi, arch)), subkey);
}
