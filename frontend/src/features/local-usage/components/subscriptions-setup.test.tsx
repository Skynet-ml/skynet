/*
 * Runs through jiti, as the last import of local-usage.test.tsx (which
 * local-usage.render.test.ts spawns inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it, mock } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

import type { CliProvider } from "@/shared/lib/cli-providers";
import { setClientLocale } from "@/shared/lib/runtime-locale";
import { SETUP_POLL_MS, resetSetupsForTests } from "../hooks/use-local-cli-usage";

(globalThis as { React?: typeof React }).React = React;
setClientLocale("en");

type Folder = "not_installed" | "signed_out" | "signed_in" | "signing_in" | "error";

/** A fake backend: each CLI's login folder, and the calls the setup made, in order. */
interface Backend {
  folders: Record<CliProvider, Folder>;
  installWorks: boolean;
  codeWorks: boolean;
  /** The sign-in time the backend gives, in seconds. */
  loginSeconds: number;
  calls: string[];
  codes: string[];
  /** How many times the usage panel read `/local/cli-usage`. */
  usageReads: number;
  /** While set, login-folder reads wait here, each answering with the state at its start. */
  heldFolders: Array<() => void> | null;
  /** The CLIs whose login folder the backend read, in order. */
  folderReads: string[];
  /** While true, an install never answers, as one that runs for minutes. */
  installHangs: boolean;
  /** Login-folder reads that answer "error" before the real state, per CLI. */
  folderErrors: Partial<Record<CliProvider, number>>;
  /** Sign-in answers that come before the CLI prints its URL and code. */
  lateUrls: number;
}

interface Page {
  backend: Backend;
  container: HTMLElement;
  click: (text: string) => Promise<void>;
  /** Let the poll timer run once, and the reads it starts answer. */
  poll: () => Promise<void>;
  /** The status text of each CLI row, in the listed order. */
  statuses: () => string[];
  /** The error line of each CLI row, or null, in the listed order. */
  errors: () => Array<string | null>;
  checked: () => boolean[];
  /** Untick the check box of `cli`. */
  untick: (cli: CliProvider) => Promise<void>;
  type: (value: string) => Promise<void>;
}

const CLIS: readonly CliProvider[] = ["claude", "codex", "antigravity"];

/** Mount `node` in a jsdom page over the fake backend, run the steps, then restore the globals. */
async function withSetup(
  node: React.ReactNode,
  folders: Partial<Record<CliProvider, Folder>>,
  steps: (page: Page) => Promise<void>,
  /** Change the fake backend before the mount. */
  before?: (backend: Backend) => void,
) {
  const backend: Backend = {
    folders: { claude: "signed_out", codex: "signed_out", antigravity: "signed_out", ...folders },
    installWorks: true,
    codeWorks: true,
    loginSeconds: 600,
    calls: [],
    codes: [],
    usageReads: 0,
    heldFolders: null,
    folderReads: [],
    installHangs: false,
    folderErrors: {},
    lateUrls: 0,
  };
  before?.(backend);
  const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
  Object.assign(dom.window, { __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true } });
  const globals = {
    window: dom.window,
    document: dom.window.document,
    HTMLElement: dom.window.HTMLElement,
    Node: dom.window.Node,
    Event: dom.window.Event,
    MouseEvent: dom.window.MouseEvent,
    IS_REACT_ACT_ENVIRONMENT: true,
    ResizeObserver: class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  };
  const saved = Object.fromEntries(
    Object.keys(globals).map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)]),
  );
  Object.assign(globalThis, globals);
  const realFetch = globalThis.fetch;
  const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
  globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/local/cli-usage")) {
      backend.usageReads += 1;
      return json({
        generated_at: "2026-12-14T12:00:00+00:00",
        windows: [],
        clis: CLIS.map((id) => ({
          cli: id,
          last_used_at: null,
          windows: {},
          quota: { status: backend.folders[id] === "signed_in" ? "ok" : "reconnect", windows: [] },
        })),
      });
    }
    const [, cli, action] = /\/local\/cli-usage\/([a-z]+)\/(.+)$/.exec(url) ?? [];
    const id = cli as CliProvider;
    if (action === "login-folder") {
      backend.folderReads.push(id);
      const errors = backend.folderErrors[id] ?? 0;
      if (errors > 0) backend.folderErrors[id] = errors - 1;
      const answer = json({ status: errors > 0 ? "error" : backend.folders[id] });
      const held = backend.heldFolders;
      if (held === null) return answer;
      return new Promise<Response>((resolve) => held.push(() => void answer.then(resolve)));
    }
    backend.calls.push(`${action} ${id}`);
    if (action === "install") {
      if (backend.installHangs) return new Promise<Response>(() => {});
      if (!backend.installWorks) return json({ status: "error" });
      backend.folders[id] = "signed_out";
      return json({ status: "installed" });
    }
    if (action === "login") {
      backend.folders[id] = "signing_in";
      const late = backend.lateUrls > 0;
      if (late) backend.lateUrls--;
      return json({
        status: "started",
        url: late ? null : `https://example.test/${id}`,
        user_code: id === "codex" && !late ? "ABCD-1234" : null,
        seconds_left: backend.loginSeconds,
      });
    }
    if (action === "login/code") {
      backend.codes.push((JSON.parse(String(init?.body)) as { code: string }).code);
      return json({ status: backend.codeWorks ? "sent" : "error" });
    }
    return json({});
  };
  mock.timers.enable({ apis: ["setTimeout"] });
  resetSetupsForTests();
  const { createRoot } = await import("react-dom/client");
  const { act } = await import("react");
  const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const settle = () => act(async () => {});
  try {
    await act(async () => {
      root.render(<TooltipProvider>{node}</TooltipProvider>);
    });
    await settle();
    await steps({
      backend,
      container,
      click: async (text) => {
        const target = [...container.querySelectorAll("button")].find(
          (item) => item.textContent === text && !item.disabled,
        );
        assert.ok(target, `no enabled ${text} button`);
        await act(async () => target.click());
        await settle();
      },
      poll: async () => {
        await act(async () => mock.timers.tick(SETUP_POLL_MS));
        await settle();
        await settle();
      },
      statuses: () => [...container.querySelectorAll("li [aria-live]")].map((item) => item.textContent ?? ""),
      errors: () => [...container.querySelectorAll("li")].map((row) => row.querySelector("[role=alert]")?.textContent ?? null),
      checked: () => [...container.querySelectorAll<HTMLInputElement>("input[type=checkbox]")].map((box) => box.checked),
      untick: async (cli) => {
        const box = container.querySelectorAll<HTMLInputElement>("input[type=checkbox]")[CLIS.indexOf(cli)];
        assert.ok(box?.checked, `${cli} is not checked`);
        await act(async () => box.click());
        await settle();
      },
      type: async (value) => {
        const input = container.querySelector<HTMLInputElement>("input:not([type=checkbox])");
        assert.ok(input, "no code box");
        await act(async () => {
          input.value = value;
        });
      },
    });
  } finally {
    act(() => root.unmount());
    mock.timers.reset();
    globalThis.fetch = realFetch;
    resetSetupsForTests();
    for (const [name, descriptor] of Object.entries(saved)) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete (globalThis as Record<string, unknown>)[name];
    }
  }
}

const { SubscriptionsSetup } = await import("./SubscriptionsSetup");
const { LocalCliUsagePanel } = await import("./LocalCliUsagePanel");
const { loadLoginFolders } = await import("../hooks/use-local-cli-usage");

void describe("SubscriptionsSetup in the tour", () => {
  void it("starts with all three CLIs checked, and Skip moves on with no install or sign-in", async () => {
    let skipped = 0;
    await withSetup(<SubscriptionsSetup variant="tour" onSkip={() => skipped++} />, {}, async (page) => {
      assert.deepEqual(page.checked(), [true, true, true]);
      await page.click("localUsage.setup.skip");
      assert.equal(skipped, 1);
      assert.deepEqual(page.backend.calls, []);
    });
  });

  void it("installs and signs in the checked CLIs one after the other, with each one's progress", async () => {
    await withSetup(
      <SubscriptionsSetup variant="tour" />,
      { claude: "not_installed" },
      async ({ backend, click, poll, statuses, container, untick, checked }) => {
        await untick("antigravity");
        assert.deepEqual(checked(), [true, true, false]);
        await click("localUsage.setup.start");
        // Claude installs and signs in first; Codex waits its turn.
        assert.deepEqual(backend.calls, ["install claude", "login claude"]);
        assert.deepEqual(statuses(), [
          "localUsage.setup.step.signing_in",
          "localUsage.setup.step.waiting",
          "localUsage.setup.status.signed_out",
        ]);
        assert.ok(container.querySelector('a[href="https://example.test/claude"][target="_blank"]'));
        assert.ok(container.querySelector("input:not([type=checkbox])"), "Claude asks for the page's code");
        backend.folders.claude = "signed_in";
        await poll();
        assert.deepEqual(backend.calls, ["install claude", "login claude", "login codex"]);
        assert.equal(statuses()[0], "localUsage.setup.status.signed_in");
        // Codex shows its device code left to right, and needs no code box.
        const code = container.querySelector("code");
        assert.equal(code?.textContent, "ABCD-1234");
        assert.equal(code?.getAttribute("dir"), "ltr");
        assert.equal(container.querySelector("input:not([type=checkbox])"), null);
        backend.folders.codex = "signed_in";
        await poll();
        assert.deepEqual(statuses().slice(0, 2), [
          "localUsage.setup.status.signed_in",
          "localUsage.setup.status.signed_in",
        ]);
        // The user unticked Antigravity, so it never started.
        assert.ok(!backend.calls.some((call) => call.endsWith("antigravity")));
      },
    );
  });

  void it("goes on to the next CLI when one fails, and tries the failed one again", async () => {
    await withSetup(
      <SubscriptionsSetup variant="tour" />,
      { claude: "not_installed", codex: "signed_in" },
      async ({ backend, click, poll, statuses, untick }) => {
        await untick("antigravity");
        backend.installWorks = false;
        await click("localUsage.setup.start");
        assert.deepEqual(statuses().slice(0, 2), [
          "localUsage.setup.step.failed",
          "localUsage.setup.status.signed_in",
        ]);
        backend.installWorks = true;
        await click("localUsage.setup.retry");
        assert.deepEqual(backend.calls, ["install claude", "install claude", "login claude"]);
        backend.folders.claude = "signed_in";
        await poll();
        assert.equal(statuses()[0], "localUsage.setup.status.signed_in");
      },
    );
  });

  void it("sends the code from the vendor's page to the running sign-in, then clears the box", async () => {
    await withSetup(<SubscriptionsSetup variant="tour" />, {}, async ({ backend, click, type, container }) => {
      await click("localUsage.setup.start");
      await type(" 123-abc ");
      await click("localUsage.setup.sendCode");
      assert.deepEqual(backend.codes, ["123-abc"]);
      assert.match(container.innerHTML, /localUsage\.setup\.codeSent/);
      assert.equal(container.querySelector<HTMLInputElement>("input:not([type=checkbox])")?.value, "");
      assert.ok(!container.innerHTML.includes("123-abc"), "the code stays in the page");
    });
  });

  void it("clears the code box also when the backend does not take the code", async () => {
    await withSetup(<SubscriptionsSetup variant="tour" />, {}, async ({ backend, click, type, container }) => {
      backend.codeWorks = false;
      await click("localUsage.setup.start");
      await type("456-def");
      await click("localUsage.setup.sendCode");
      assert.equal(container.querySelector<HTMLInputElement>("input:not([type=checkbox])")?.value, "");
      assert.match(container.innerHTML, /localUsage\.setup\.codeFailed/);
    });
  });

  void it("says that an install runs, and why a failed install failed, until the retry", async () => {
    await withSetup(
      <SubscriptionsSetup variant="tour" />,
      { claude: "not_installed", codex: "signed_in", antigravity: "signed_in" },
      async ({ backend, click, container, errors, poll }) => {
        backend.installWorks = false;
        await click("localUsage.setup.start");
        assert.deepEqual(errors(), ["localUsage.setup.error.install", null, null]);
        backend.installWorks = true;
        backend.installHangs = true;
        await click("localUsage.setup.retry");
        assert.match(container.innerHTML, /localUsage\.setup\.installHint/);
        assert.deepEqual(errors(), [null, null, null], "the retry clears the old error");
        backend.installHangs = false;
        await poll();
      },
    );
  });

  void it("names the failure: a check, a sign-in that ended, or one whose time ran out", async () => {
    await withSetup(
      <SubscriptionsSetup variant="tour" />,
      { claude: "error" },
      async ({ backend, click, poll, errors }) => {
        backend.loginSeconds = 0;
        await click("localUsage.setup.start");
        // Claude's check fails; Codex's sign-in is still running when its time ends.
        await poll();
        assert.deepEqual(errors().slice(0, 2), ["localUsage.setup.error.check", "localUsage.setup.error.timeout"]);
        backend.folders.antigravity = "signed_out";
        // Antigravity's sign-in ends with the folder still signed out.
        await poll();
        assert.equal(errors()[2], "localUsage.setup.error.sign_in");
      },
    );
  });
});

void describe("SubscriptionsSetup edge cases", () => {
  void it("fails a sign-in whose time runs out, then goes on to the next CLI", async () => {
    await withSetup(<SubscriptionsSetup variant="tour" />, {}, async ({ backend, click, poll, statuses }) => {
      backend.loginSeconds = 0;
      await click("localUsage.setup.start");
      await poll();
      assert.equal(statuses()[0], "localUsage.setup.step.failed");
      assert.deepEqual(backend.calls, ["login claude", "login codex"]);
    });
  });

  void it("adds a later request to the running queue once", async () => {
    await withSetup(<SubscriptionsSetup variant="tour" />, {}, async ({ backend, click, poll }) => {
      await click("localUsage.setup.start");
      const { act } = await import("react");
      const { setUpClis } = await import("../hooks/use-local-cli-usage");
      await act(async () => {
        void setUpClis(["claude", "codex", "antigravity"]);
      });
      for (const cli of CLIS) {
        backend.folders[cli] = "signed_in";
        await poll();
      }
      assert.deepEqual(backend.calls, ["login claude", "login codex", "login antigravity"]);
    });
  });

  void it("waits through a failed read while a sign-in runs", async () => {
    await withSetup(<SubscriptionsSetup variant="tour" />, {}, async ({ backend, click, poll, statuses }) => {
      await click("localUsage.setup.start");
      backend.folderErrors.claude = 1;
      await poll();
      assert.equal(statuses()[0], "localUsage.setup.step.signing_in");
      backend.folders.claude = "signed_in";
      await poll();
      assert.equal(statuses()[0], "localUsage.setup.status.signed_in");
    });
  });

  void it("fails the sign-in after three failed reads in a row", async () => {
    await withSetup(<SubscriptionsSetup variant="tour" />, {}, async ({ backend, click, poll, statuses }) => {
      await click("localUsage.setup.start");
      backend.folderErrors.claude = 3;
      await poll();
      await poll();
      assert.equal(statuses()[0], "localUsage.setup.step.signing_in");
      await poll();
      assert.equal(statuses()[0], "localUsage.setup.step.failed");
    });
  });

  void it("asks again for a sign-in URL that comes late", async () => {
    await withSetup(<SubscriptionsSetup variant="tour" />, {}, async ({ backend, click, poll, container }) => {
      backend.lateUrls = 1;
      await click("localUsage.setup.start");
      assert.equal(container.querySelector("a[href]"), null);
      await poll();
      assert.equal(container.querySelector("a[href]")?.getAttribute("href"), "https://example.test/claude");
      assert.deepEqual(backend.calls, ["login claude", "login claude"]);
      await poll();
      assert.deepEqual(backend.calls, ["login claude", "login claude"]);
    });
  });

  void it("does not start a new sign-in when the one with no URL ended", async () => {
    await withSetup(<SubscriptionsSetup variant="tour" />, {}, async ({ backend, click, poll, statuses, untick }) => {
      await untick("antigravity");
      backend.lateUrls = 1;
      await click("localUsage.setup.start");
      backend.folders.claude = "signed_out";
      backend.folders.codex = "signed_in";
      await poll();
      assert.equal(statuses()[0], "localUsage.setup.step.failed");
      assert.deepEqual(backend.calls, ["login claude"]);
    });
  });

  void it("reads each folder once when the tour card and the Usage panel mount together", async () => {
    await withSetup(
      <>
        <SubscriptionsSetup variant="tour" />
        <SubscriptionsSetup variant="settings" />
      </>,
      {},
      async ({ backend }) => {
        assert.deepEqual([...backend.folderReads].sort(), [...CLIS].sort());
      },
    );
  });

  void it("does not read the folder of a CLI whose setup runs", async () => {
    await withSetup(
      <SubscriptionsSetup variant="tour" />,
      { claude: "not_installed" },
      async ({ backend, click, statuses, untick }) => {
        await untick("antigravity");
        backend.installHangs = true;
        await click("localUsage.setup.start");
        assert.deepEqual(statuses().slice(0, 2), ["localUsage.setup.step.installing", "localUsage.setup.step.waiting"]);
        backend.folderReads = [];
        await loadLoginFolders();
        assert.deepEqual(backend.folderReads, ["antigravity"]);
      },
    );
  });

  void it("reads a folder again until a sign-in from elsewhere ends", async () => {
    await withSetup(<SubscriptionsSetup variant="settings" />, { claude: "signing_in" }, async ({ backend, poll, statuses }) => {
      assert.equal(statuses()[0], "localUsage.setup.step.signing_in");
      backend.folders.claude = "signed_out";
      backend.folderReads = [];
      await poll();
      assert.equal(statuses()[0], "localUsage.setup.status.signed_out");
      assert.deepEqual(backend.folderReads, ["claude"], "only the CLI that signs in is read again");
      const reads = backend.folderReads.length;
      await poll();
      assert.equal(backend.folderReads.length, reads);
    });
  });

  void it("says so when the backend does not take the code", async () => {
    await withSetup(<SubscriptionsSetup variant="tour" />, {}, async ({ backend, click, type, container }) => {
      backend.codeWorks = false;
      await click("localUsage.setup.start");
      await type("123");
      await click("localUsage.setup.sendCode");
      assert.match(container.innerHTML, /localUsage\.setup\.codeFailed/);
    });
  });
});

void describe("loadLoginFolders", () => {
  void it("reads again after a running read when the caller knows of a change, so a sign-out during it shows", async () => {
    await withSetup(
      <SubscriptionsSetup variant="settings" />,
      { claude: "signed_in" },
      async ({ backend, statuses }) => {
        const { act } = await import("react");
        backend.heldFolders = [];
        let first: Promise<void> = Promise.resolve();
        await act(async () => {
          first = loadLoginFolders();
        });
        backend.folders.claude = "signed_out";
        const again = loadLoginFolders(true);
        assert.equal(again, first, "a second call joins the running read");
        const held = backend.heldFolders;
        backend.heldFolders = null;
        await act(async () => {
          held.forEach((release) => release());
          await again;
        });
        assert.equal(statuses()[0], "localUsage.setup.status.signed_out");
      },
    );
  });
});

void describe("SubscriptionsSetup in Settings", () => {
  void it("offers one action per CLI state, with no check boxes", async () => {
    await withSetup(
      <SubscriptionsSetup variant="settings" />,
      { claude: "not_installed", codex: "signed_out", antigravity: "signed_in" },
      async ({ container, statuses, click, backend }) => {
        assert.equal(container.querySelectorAll("input[type=checkbox]").length, 0);
        assert.deepEqual(statuses(), [
          "localUsage.setup.status.not_installed",
          "localUsage.setup.status.signed_out",
          "localUsage.setup.status.signed_in",
        ]);
        const actions = [...container.querySelectorAll("li")].map(
          (row) => row.querySelector("button")?.textContent ?? null,
        );
        assert.deepEqual(actions, ["localUsage.setup.add", "localUsage.setup.signIn", null]);
        await click("localUsage.setup.signIn");
        assert.deepEqual(backend.calls, ["login codex"]);
      },
    );
  });

  void it("offers a retry when the folder read fails", async () => {
    await withSetup(<SubscriptionsSetup variant="settings" />, { claude: "error" }, async ({ container }) => {
      assert.equal(container.querySelector("li button")?.textContent, "localUsage.setup.retry");
    });
  });
});

void describe("SubscriptionsSetup in the Usage panel", () => {
  void it("frames the setup for the tour, and reads usage again when a CLI signs in", async () => {
    await withSetup(
      <LocalCliUsagePanel />,
      { claude: "signed_in", antigravity: "signed_in" },
      async ({ backend, container, click, poll, statuses }) => {
        assert.ok(container.querySelector('[data-setup="cli-subscriptions"] li'), "no tour anchor on the setup");
        const before = backend.usageReads;
        await click("localUsage.setup.signIn");
        backend.folders.codex = "signed_in";
        await poll();
        assert.equal(statuses()[1], "localUsage.setup.status.signed_in");
        assert.ok(backend.usageReads > before, "no usage read after the sign-in");
      },
    );
  });

  void it("shows the folder state again when a CLI signs out after its setup", async () => {
    await withSetup(<SubscriptionsSetup variant="settings" />, {}, async ({ backend, click, poll, statuses, container }) => {
      await click("localUsage.setup.signIn");
      backend.folders.claude = "signed_in";
      await poll();
      assert.equal(statuses()[0], "localUsage.setup.status.signed_in");
      backend.folders.claude = "signed_out";
      const { act } = await import("react");
      await act(async () => loadLoginFolders());
      assert.equal(statuses()[0], "localUsage.setup.status.signed_out");
      assert.equal(container.querySelector("li button")?.textContent, "localUsage.setup.signIn");
    });
  });
});
