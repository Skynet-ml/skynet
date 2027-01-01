import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { logonTask, taskName } from "../src/main/background-task-win32";

const source = fs.readFileSync(path.join(__dirname, "..", "build", "installer.nsh"), "utf8");

/** The uninstall code that makensis compiles for one app: its `!if` branches and its defines. */
function uninstallCode(appId: string, productName: string): string {
  const defines: Record<string, string> = { APP_ID: appId, PRODUCT_NAME: productName };
  const fill = (line: string) => line.replace(/\$\{(\w+)\}/g, (all, name: string) => defines[name] ?? all);
  const branches: boolean[] = [];
  const code: string[] = [];
  for (const raw of source.split("\n")) {
    const line = fill(raw.trim());
    const test = /^!if "(.*)" == "(.*)"$/.exec(line);
    const define = /^!define (\w+) "(.*)"$/.exec(line);
    if (test) branches.push(test[1] === test[2]);
    else if (line === "!else") branches.push(!branches.pop());
    else if (line === "!endif") branches.pop();
    else if (branches.includes(false) || line.startsWith(";")) continue;
    else if (define) defines[define[1]] = define[2];
    else code.push(line);
  }
  return code.join("\n");
}

describe("Windows uninstall", () => {
  const production = uninstallCode("com.skynetml.desktop", "Skynet");
  const staging = uninstallCode("com.skynetml.desktop.staging", "Skynet Staging");

  it("removes the link handler of its own app only", () => {
    const deleted = (code: string) => [...code.matchAll(/DeleteRegKey HKCU "(.+)"/g)].map((m) => m[1]);
    expect(deleted(production)).toEqual(["Software\\Classes\\skynet"]);
    expect(deleted(staging)).toEqual(["Software\\Classes\\skynet-staging"]);
    expect(staging).toContain('ReadRegStr $R0 HKCU "Software\\Classes\\skynet-staging\\shell\\open\\command" ""');
  });

  it("deletes the shared updater folder only when the other app is not there", () => {
    const whenAbsent = (scheme: string) =>
      `ReadRegStr $R0 HKCU "Software\\Classes\\${scheme}\\shell\\open\\command" ""\nStrCpy $R0 $R0 -6 1\n\${IfNot} \${FileExists} $R0\nRMDir /r "$LOCALAPPDATA\\skynet-desktop-updater"`;
    // StrCpy with -6 and 1 drops the last 6 characters and the first one.
    expect('"C:\\Apps\\Skynet.exe" "%1"'.slice(1, -6)).toBe("C:\\Apps\\Skynet.exe");
    expect(production).toContain(whenAbsent("skynet-staging"));
    expect(staging).toContain(whenAbsent("skynet"));
  });

  it("removes the sign-in task of its own app only, and only when it starts this copy", () => {
    for (const [code, appId, product] of [
      [production, "com.skynetml.desktop", "Skynet"],
      [staging, "com.skynetml.desktop.staging", "Skynet Staging"],
    ] as const) {
      expect(code).toContain(`StrCpy $R2 "$APPDATA\\${product}\\local\\${appId}.background.xml"`);
      const name = taskName(appId, "$R3\\$R4");
      expect(code.match(/schtasks\.exe.*/g)).toEqual([`schtasks.exe" /Delete /TN "${name}" /F'`]);
      // The copy of the task has a line that starts with the text that the uninstaller looks for.
      const start = /StrCpy \$R3 "( *<Command>)\$INSTDIR\\"/.exec(code)![1];
      const task = logonTask({ execPath: "C:\\Apps\\Skynet.exe", flag: "--x", homeDir: "C:\\", userId: "PC\\me", name });
      expect(task.split("\n").filter((line) => line.startsWith(`${start}C:\\Apps\\`))).toHaveLength(1);
      const check = code.indexOf("${If} $R0 == $R3");
      expect(check).toBeGreaterThan(code.indexOf("FileReadUTF16LE $R4 $R0"));
      expect(code.indexOf("schtasks.exe")).toBeGreaterThan(check);
    }
  });

  it("names the data folders of its own app", () => {
    expect(production).toContain("$APPDATA\\Skynet and $LOCALAPPDATA\\Skynet.");
    expect(staging).toContain("$APPDATA\\Skynet Staging and $LOCALAPPDATA\\Skynet Staging.");
  });
});
