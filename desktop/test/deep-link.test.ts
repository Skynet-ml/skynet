import fs from "node:fs";
import path from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useAppScheme } from "../src/main/app-url";
import { appUserModelId, parseAppLink, receiveAppLinks, relaunchArgs } from "../src/main/deep-link";

type Listener = (event: { preventDefault: () => void }, value: never) => void;

const EXE = "C:\\Program Files\\Skynet\\Skynet.exe";
const SIGN_IN = "skynet://link/callback?code=secret-code&state=secret-state";
const CODE = { kind: "code", code: "secret-code", state: "secret-state" };

function setup(opts: { platform?: NodeJS.Platform; argv?: string[]; minimized?: boolean; noWindow?: boolean; quitting?: boolean } = {}) {
  const calls: string[] = [];
  const handlers: Record<string, Listener> = {};
  const win = {
    isMinimized: () => opts.minimized ?? false,
    restore: () => void calls.push("restore"),
    show: () => void calls.push("show"),
    focus: () => void calls.push("focus"),
  };
  const app = {
    on: (name: string, fn: Listener) => void (handlers[name] = fn),
    focus: (options: unknown) => void calls.push(`app.focus ${JSON.stringify(options)}`),
  };
  const onLink = vi.fn(() => void calls.push("link"));
  const onSecondLaunch = vi.fn(() => opts.quitting ?? false);
  const log = vi.fn();
  receiveAppLinks({
    app: app as never,
    appWindow: () => (opts.noWindow ? null : win),
    onLink,
    onSecondLaunch,
    log,
    platform: opts.platform ?? "win32",
    argv: opts.argv ?? [EXE],
  });
  const event = { preventDefault: vi.fn() };
  return {
    calls,
    onLink,
    onSecondLaunch,
    log,
    event,
    openUrl: (url: string) => handlers["open-url"](event, url as never),
    secondLaunch: (argv: string[]) => handlers["second-instance"](event, argv as never),
  };
}

afterEach(() => useAppScheme(null));

describe("the three link sources", () => {
  it("reads open-url", () => {
    const { openUrl, onLink, event } = setup({ platform: "darwin" });
    openUrl(SIGN_IN);
    expect(event.preventDefault).toHaveBeenCalledOnce();
    expect(onLink).toHaveBeenCalledExactlyOnceWith(CODE);
  });

  it("reads the command line of a second launch, after other arguments", () => {
    const { secondLaunch, onLink } = setup();
    secondLaunch([EXE, "--allow-file-access-from-files", "--original-process-start-time=1", "C:\\note.txt", "https://example.com/", SIGN_IN]);
    expect(onLink).toHaveBeenCalledExactlyOnceWith(CODE);
  });

  it("reads the command line of a cold start on Windows, before there is a window", () => {
    const { onLink, calls } = setup({ argv: [EXE, "--some-flag", "skynet://open"], noWindow: true });
    expect(onLink).toHaveBeenCalledExactlyOnceWith({ kind: "open" });
    expect(calls).toEqual(["link"]);
  });

  it("reads the first command line on Linux also, and not on macOS", () => {
    expect(setup({ platform: "linux", argv: [EXE, "skynet://open"] }).onLink).toHaveBeenCalledOnce();
    expect(setup({ platform: "darwin", argv: [EXE, "skynet://open"] }).onLink).not.toHaveBeenCalled();
  });

  it("does nothing for a launch without a link", () => {
    const { secondLaunch, onLink, log, calls } = setup();
    secondLaunch([EXE, "--flag=skynet://open", "SKYNET", "skynet-staging://open"]);
    expect(onLink).not.toHaveBeenCalled();
    expect(log).not.toHaveBeenCalled();
    expect(calls).toEqual(["focus"]);
  });

  it("leaves a second launch to the quit when the app quits", () => {
    const { secondLaunch, onSecondLaunch, onLink, calls } = setup({ quitting: true });
    secondLaunch([EXE, SIGN_IN]);
    expect(onSecondLaunch).toHaveBeenCalledExactlyOnceWith([EXE, SIGN_IN]);
    expect(onLink).not.toHaveBeenCalled();
    expect(calls).toEqual([]);
  });
});

describe("relaunchArgs", () => {
  const first = [EXE, "--some-flag", "skynet://connectors/callback?status=failed"];

  it("drops the used link and keeps the other arguments", () => {
    expect(relaunchArgs(first, [[EXE]])).toEqual(["--some-flag"]);
  });

  it("carries only the latest valid link of the later launches, as the last argument", () => {
    expect(relaunchArgs(first, [[EXE, "--other", SIGN_IN]])).toEqual(["--some-flag", SIGN_IN]);
    expect(relaunchArgs(first, [[EXE, 'skynet://open" --other']])).toEqual(["--some-flag"]);
    expect(relaunchArgs(first, [[EXE], [EXE, "skynet://open"], [EXE, SIGN_IN], [EXE, "skynet://unknown"], [EXE]])).toEqual(["--some-flag", SIGN_IN]);
  });
});

describe("validation", () => {
  const BAD = [
    "skynet://link/callback/../../secret-code",
    "skynet://user:secret-code@link/callback?code=a&state=b",
    "skynet://[secret-code",
    'skynet://open" --secret-code',
    "skynet://open/%00secret-code",
    "skynet://connectors/callback?status=authorized&connection=<secret-code>&handle=a b",
  ];

  it("refuses a bad link from every source, and never logs it", () => {
    for (const raw of BAD) {
      const cold = setup({ argv: [EXE, raw] });
      const running = setup();
      running.openUrl(raw);
      running.secondLaunch([EXE, raw]);
      for (const { onLink, log } of [cold, running]) {
        expect(onLink, raw).not.toHaveBeenCalled();
        expect(log).toHaveBeenCalledWith("ignored an unknown skynet:// URL");
        expect(JSON.stringify(log.mock.calls)).not.toContain("secret-code");
      }
    }
  });

  it("never logs a valid sign-in link", () => {
    const { openUrl, secondLaunch, log } = setup({ argv: [EXE, SIGN_IN] });
    openUrl(SIGN_IN);
    secondLaunch([EXE, SIGN_IN]);
    expect(log).not.toHaveBeenCalled();
  });

  it("keeps only a plain error key, because the caller logs it", () => {
    expect(parseAppLink("skynet://link/callback?error=server_error&state=s")).toEqual({ kind: "error", error: "server_error", state: "s" });
    expect(parseAppLink("skynet://link/callback?error=secret%0Aline&state=s")).toEqual({ kind: "error", error: "unknown", state: "s" });
    expect(parseAppLink("skynet://link/callback?error=access_denied&state=s")).toEqual({ kind: "denied", state: "s" });
  });
});

describe("a prompt link", () => {
  it("opens the page that asks the user, with the text after the #", () => {
    const { openUrl, onLink, log } = setup();
    openUrl("skynet://new?prompt=Fix%20the%20build%20%26%20test&repo=owner/name&cli=codex&model=gpt&run=now");
    expect(onLink).toHaveBeenCalledExactlyOnceWith({ kind: "prompt", path: "/new#prompt=Fix+the+build+%26+test&repo=owner%2Fname&cli=codex&model=gpt" });
    expect(log).not.toHaveBeenCalled();
    // The form that the hosted page writes (makeAppLink in the web app).
    expect(parseAppLink("skynet://new?prompt=Fix+%26+%22test%22%0Ait&repo=acme%2Fshop&cli=Codex")).toEqual({
      kind: "prompt",
      path: "/new#prompt=Fix+%26+%22test%22%0Ait&repo=acme%2Fshop&cli=Codex",
    });
    expect(parseAppLink("skynet://new/?prompt=%D7%A9%D7%9C%D7%95%D7%9D")).toEqual({ kind: "prompt", path: "/new#prompt=%D7%A9%D7%9C%D7%95%D7%9D" });
  });

  it("carries a pull request, also without a prompt, and the chat that gets the prompt", () => {
    expect(parseAppLink("skynet://new?pr=acme/shop/7")).toEqual({ kind: "prompt", path: "/new#pr=acme%2Fshop%2F7" });
    expect(parseAppLink("skynet://new?prompt=hi&chat=c1")).toEqual({ kind: "prompt", path: "/new#prompt=hi&chat=c1" });
    expect(parseAppLink("skynet://new?chat=c1")).toBeNull();
  });

  it("waits for the web app on a cold start, and goes along with a relaunch", () => {
    const link = "skynet://new?prompt=hi";
    expect(setup({ argv: [EXE, link], noWindow: true }).onLink).toHaveBeenCalledOnce();
    expect(relaunchArgs([EXE], [[EXE, link]])).toEqual([link]);
  });

  it("refuses another address, a command line and a very long text, and never logs it", () => {
    for (const raw of [
      "skynet://new",
      "skynet://new?repo=owner/secret-code",
      "skynet://new/secret-code?prompt=hi",
      "skynet://new:80/?prompt=secret-code",
      "skynet://me:secret-code@new?prompt=hi",
      'skynet://new?prompt=hi" --secret-code',
      `skynet://new?prompt=secret-code${"a".repeat(100_000)}`,
    ]) {
      const { openUrl, onLink, log } = setup();
      openUrl(raw);
      expect(onLink, raw.slice(0, 60)).not.toHaveBeenCalled();
      expect(JSON.stringify(log.mock.calls)).toBe('[["ignored an unknown skynet:// URL"]]');
    }
  });
});

describe("the window after a link", () => {
  it("is restored and focused on Windows, before the link runs", () => {
    const { openUrl, calls } = setup({ minimized: true });
    openUrl("skynet://open");
    expect(calls).toEqual(["restore", "focus", "link"]);
  });

  it("is never shown here: a window that still loads shows itself when it is ready", () => {
    const { secondLaunch, calls } = setup();
    secondLaunch([EXE, "skynet://open"]);
    expect(calls).not.toContain("show");
  });

  it("keeps the macOS steps", () => {
    const { openUrl, calls } = setup({ platform: "darwin", minimized: true });
    openUrl("skynet://open");
    openUrl(SIGN_IN);
    expect(calls).toEqual(["restore", "focus", "link", "restore", 'app.focus {"steal":true}', "focus", "link"]);
  });
});

describe("appUserModelId", () => {
  it("is the app id of the build", () => {
    const desktop = path.join(__dirname, "..");
    expect(fs.readFileSync(path.join(desktop, "electron-builder.yml"), "utf8")).toMatch(new RegExp(`^appId: ${appUserModelId()}\\r?$`, "m"));
    useAppScheme("staging");
    expect(fs.readFileSync(path.join(desktop, "scripts", "release-mac.mjs"), "utf8")).toContain(`appId: "${appUserModelId()}", scheme: "skynet-staging"`);
  });
});
