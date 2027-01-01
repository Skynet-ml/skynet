import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { cleanForHelp, helpDetails } from "../src/main/help-details";
import { hideHome } from "../src/main/log-report";

const HOME = "/Users/jane.doe";
let dir: string;

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "help-details-"));
});

afterEach(() => {
  fs.rmSync(dir, { recursive: true, force: true });
});

const details = () => helpDetails({ logsDir: dir, version: "1.2.3", system: "darwin 27 arm64", home: HOME });

describe("helpDetails", () => {
  it("cleans the log before it leaves the main process", () => {
    const token = ["gh", "p_", "a".repeat(36)].join("");
    fs.writeFileSync(
      path.join(dir, "desktop.log"),
      `opened ${HOME}/Projects/app\nAuthorization: Bearer abcdefghijkl\nAPI_KEY=abc123 for jane@example.com\nclone with ${token}\n`,
    );
    fs.writeFileSync(path.join(dir, "api.log"), "GET /health 200\n");
    const { log, version, system } = details();
    expect([version, system]).toEqual(["1.2.3", "darwin 27 arm64"]);
    for (const secret of ["jane", "abcdefghijkl", "abc123", token]) expect(log).not.toContain(secret);
    expect(log).toContain("opened ~/Projects/app");
    expect(log).toContain("--- api.log ---\nGET /health 200");
  });

  it("gives no log text when there is no log", () => {
    expect(details().log).toBe("");
  });
});

describe("hideHome", () => {
  it.each([
    ["/Users/jane.doe/x.ts", "~/x.ts"],
    ["/Users/other/x.ts", "~/x.ts"],
    ["/home/runner/work", "~/work"],
    ["C:\\Users\\Jane\\app", "~\\app"],
    ["file=%2FUsers%2Fjane.doe%2Fx", "file=~%2Fx"],
    ["projects/-Users-jane.doe-app", "projects/-~-app"],
    ["/Users/Shared/x", "/Users/Shared/x"],
    ["/usr/local/bin", "/usr/local/bin"],
  ])("changes %s to %s", (text, clean) => {
    expect(hideHome(text, HOME)).toBe(clean);
  });
});

it("cleans a conversation the same way", () => {
  expect(cleanForHelp("mail jane@example.com about /Users/jane.doe/a", HOME)).toBe("mail ***@*** about ~/a");
});
