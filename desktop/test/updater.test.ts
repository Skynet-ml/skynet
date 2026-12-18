import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("electron", () => ({ app: { isPackaged: false }, autoUpdater: {}, dialog: {}, Menu: {} }));

const { checkStep, feedUrl, hostedApiOrigin, readStamp, teamIdFromCodesign, updateOffReason } = await import("../src/main/updater");

describe("updateOffReason", () => {
  it("runs on a packaged app with a Developer ID", () => {
    expect(updateOffReason({ isPackaged: true, env: {}, teamId: "ABCDE12345" })).toBeNull();
  });

  it("stays off for an unpackaged app", () => {
    expect(updateOffReason({ isPackaged: false, env: {}, teamId: "ABCDE12345" })).toBe("the app is not packaged");
  });

  it("stays off with the opt-out", () => {
    expect(updateOffReason({ isPackaged: true, env: { SKYNET_DESKTOP_NO_UPDATE: "1" }, teamId: "ABCDE12345" })).toBe(
      "SKYNET_DESKTOP_NO_UPDATE=1",
    );
  });

  it("stays off for an ad-hoc app", () => {
    expect(updateOffReason({ isPackaged: true, env: {}, teamId: null })).toBe("the app has no Developer ID signature");
  });
});

describe("checkStep", () => {
  const idle = { offReason: null, downloaded: false, checking: false, downloading: false };

  it("checks when no check runs", () => {
    expect(checkStep(idle)).toBe("check");
  });

  it("does not start a second check during a download", () => {
    expect(checkStep({ ...idle, checking: true, downloading: true })).toBe("downloading");
  });

  it("does not start a second check while one runs", () => {
    expect(checkStep({ ...idle, checking: true })).toBe("checking");
  });

  it("does not check again after a download", () => {
    expect(checkStep({ ...idle, downloaded: true })).toBe("downloaded");
  });

  it("does not check when the updater is off", () => {
    expect(checkStep({ ...idle, offReason: "the app is not packaged", checking: true })).toBe("off");
  });
});

describe("teamIdFromCodesign", () => {
  it("reads the Team ID of a Developer ID signature", () => {
    const out = "Executable=/Applications/Skynet.app/Contents/MacOS/Skynet\nIdentifier=com.skynetml.desktop\nTeamIdentifier=ABCDE12345\n";
    expect(teamIdFromCodesign(out)).toBe("ABCDE12345");
  });

  it("returns null for an ad-hoc signature", () => {
    expect(teamIdFromCodesign("Identifier=com.skynetml.desktop\nSignature=adhoc\nTeamIdentifier=not set\n")).toBeNull();
  });

  it("returns null when there is no Team ID", () => {
    expect(teamIdFromCodesign("code object is not signed at all\n")).toBeNull();
  });
});

describe("feed URL", () => {
  it("asks the production API without a stamp", () => {
    expect(feedUrl(hostedApiOrigin(null), "arm64", "0.2.0")).toBe(
      "https://api.skynetml.com/api/desktop/darwin/arm64/squirrel/update?version=0.2.0",
    );
  });

  it("asks the staging API for a staging build", () => {
    expect(hostedApiOrigin("staging\n")).toBe("https://api-staging.skynetml.com");
    expect(hostedApiOrigin("production")).toBe("https://api.skynetml.com");
  });
});

describe("readStamp", () => {
  let dir: string;

  beforeEach(() => {
    dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-updater-"));
  });

  afterEach(() => {
    fs.rmSync(dir, { recursive: true, force: true });
  });

  it("reads the stamp of the bundled backend", () => {
    fs.mkdirSync(path.join(dir, "backend", "core"), { recursive: true });
    fs.writeFileSync(path.join(dir, "backend", "core", "hosted_target.txt"), "staging\n");
    expect(readStamp(dir)).toBe("staging\n");
  });

  it("returns null without a stamp", () => {
    expect(readStamp(dir)).toBeNull();
  });
});
