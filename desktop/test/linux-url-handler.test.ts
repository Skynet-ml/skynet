import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { appImageOpener, execWord, registerLinuxScheme } from "../src/main/linux-url-handler";

let home: string;
beforeEach(() => {
  home = fs.mkdtempSync(path.join(os.tmpdir(), "url-handler-"));
  for (const tool of ["xdg-mime", "update-desktop-database"]) {
    fs.writeFileSync(path.join(home, tool), `#!/bin/sh\necho "${tool} $*" >> "${home}/calls"\n`, { mode: 0o755 });
  }
  fs.writeFileSync(path.join(home, "icon.png"), "png");
  vi.stubEnv("PATH", `${home}:/usr/bin:/bin`);
});
afterEach(() => {
  vi.unstubAllEnvs();
  fs.rmSync(home, { recursive: true, force: true });
});

const register = (change: Partial<Parameters<typeof registerLinuxScheme>[0]> = {}) =>
  registerLinuxScheme({
    appId: "com.example.app",
    name: "Example",
    scheme: "example",
    dataHome: path.join(home, "share"),
    execPath: "/opt/Example/example",
    appImage: null,
    icon: path.join(home, "icon.png"),
    ...change,
  });
const entry = () => fs.readFileSync(path.join(home, "share", "applications", "com.example.app.url-handler.desktop"), "utf8");

it("gives the links of the scheme to the installed app", async () => {
  await register();
  expect(entry()).toContain("Exec=/opt/Example/example %U\n");
  expect(entry()).toContain("MimeType=x-scheme-handler/example;\n");
  expect(entry()).toContain("NoDisplay=true\n");
  expect(fs.readFileSync(path.join(home, "calls"), "utf8").split("\n")).toEqual([
    `update-desktop-database ${path.join(home, "share", "applications")}`,
    "xdg-mime default com.example.app.url-handler.desktop x-scheme-handler/example",
    "",
  ]);
});

it("uses a link without a space for a path with a space, also the second time", async () => {
  await register({ execPath: "/opt/Example Staging/example" });
  await register({ execPath: "/opt/Example Staging/example" });
  const link = path.join(home, "share", "com.example.app", "app");
  expect(fs.readlinkSync(link)).toBe("/opt/Example Staging/example");
  expect(entry()).toContain(`Exec=${link} %U\n`);
});

it("goes through a script for an AppImage, never to the mount", async () => {
  await register({ execPath: "/tmp/.mount_x/example", appImage: "/home/u/Example.AppImage" });
  const script = path.join(home, "share", "com.example.app", "open-url");
  expect(entry()).toContain(`Exec=${script} %U\n`);
  expect(entry()).not.toContain(".mount_");
  expect(fs.statSync(script).mode & 0o111).toBe(0o111);
});

it("tells when the system refuses the handler, and goes on without the cache tool", async () => {
  fs.writeFileSync(path.join(home, "update-desktop-database"), "#!/bin/sh\nexit 1\n");
  await register();
  fs.writeFileSync(path.join(home, "xdg-mime"), "#!/bin/sh\nexit 3\n");
  await expect(register()).rejects.toThrow("xdg-mime failed");
});

it("starts the AppImage with the link when the app does not run", () => {
  const app = path.join(home, "it's an app");
  fs.writeFileSync(app, '#!/bin/sh\nprintf "%s" "$1"\n', { mode: 0o755 });
  const script = path.join(home, "open");
  fs.writeFileSync(script, appImageOpener({ appImage: app, execPath: "/tmp/.mount_x/example", pid: 999_999 }), { mode: 0o755 });
  const link = "example://new?prompt=a%20b$(id)";
  expect(execFileSync(script, [link], { encoding: "utf8" })).toBe(link);
});

it("writes a path for the two readers of the Exec line", () => {
  expect(execWord("/opt/a/b")).toBe("/opt/a/b");
  expect(execWord("/opt/50%/b")).toBe("/opt/50%%/b");
  expect(execWord("/opt/a b$c")).toBe('"/opt/a b\\\\$c"');
});
