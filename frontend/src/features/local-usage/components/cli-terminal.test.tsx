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
import { setCodeAppearance } from "@/shared/lib/code-appearance";
import { setClientLocale } from "@/shared/lib/runtime-locale";
import { SETUP_POLL_MS, resetSetupsForTests } from "../hooks/use-local-cli-usage";
import type { CliUpdate } from "../lib/cli-update";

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
  /** The pages the terminal opened in the browser, in order. */
  opened: string[];
  /** How many times the page heard that a CLI account changed. */
  accountEvents: number;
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
  /** Codex sign-in answers that have the URL but not yet the code. */
  lateCodes: number;
  /** The version checks, and how many times the app read them. */
  updates: CliUpdate[];
  updateReads: number;
  /** While true, a version check gets no answer. */
  updatesFail: boolean;
  /** While set, version checks wait here, each answering with the versions at its start. */
  heldUpdates: Array<() => void> | null;
  /** The usage status of a signed-in CLI. */
  signedInQuota: "ok" | "unknown" | "unavailable";
}

interface Page {
  backend: Backend;
  container: HTMLElement;
  click: (text: string) => Promise<void>;
  /** Click a CLI in the menu. */
  pick: (cli: CliProvider) => Promise<void>;
  /** Press a key on the CLI menu. */
  key: (key: string) => Promise<void>;
  /** Let the poll timer run once, and the reads it starts answer. */
  poll: () => Promise<void>;
  /** The status text of each CLI in the menu, in the listed order. */
  statuses: () => string[];
  /** The error line of each CLI's log, or null, in the listed order. */
  errors: () => Array<string | null>;
  type: (value: string) => Promise<void>;
}

const CLIS: readonly CliProvider[] = ["claude", "codex", "antigravity"];

// Compare elements with ===: a failed assert.equal prints the whole jsdom graph and can fill the memory.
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
    opened: [],
    accountEvents: 0,
    usageReads: 0,
    heldFolders: null,
    folderReads: [],
    installHangs: false,
    folderErrors: {},
    lateUrls: 0,
    lateCodes: 0,
    updates: [],
    updateReads: 0,
    updatesFail: false,
    heldUpdates: null,
    signedInQuota: "ok",
  };
  before?.(backend);
  const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
  // React picks its old-IE input polyfill when it loads without a DOM, and that polyfill calls these on focus.
  Object.assign(dom.window.HTMLElement.prototype, { attachEvent() {}, detachEvent() {} });
  dom.window.open = (url) => {
    backend.opened.push(String(url));
    return null;
  };
  dom.window.addEventListener(ACCOUNTS_CHANGED_EVENT, () => {
    backend.accountEvents += 1;
  });
  resetOpenedPagesForTests();
  Object.assign(dom.window, { __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true } });
  const globals = {
    window: dom.window,
    document: dom.window.document,
    Element: dom.window.Element,
    HTMLElement: dom.window.HTMLElement,
    SVGElement: dom.window.SVGElement,
    Node: dom.window.Node,
    getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
    Event: dom.window.Event,
    CustomEvent: dom.window.CustomEvent,
    MouseEvent: dom.window.MouseEvent,
    KeyboardEvent: dom.window.KeyboardEvent,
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
          quota:
            backend.folders[id] === "signed_in"
              ? { status: backend.signedInQuota, windows: [{ window: "5h", used_percent: 40, resets_at: null }] }
              : { status: "reconnect", windows: [] },
        })),
      });
    }
    if (url.endsWith("/local/cli-usage/updates")) {
      backend.updateReads += 1;
      if (backend.updatesFail) return Promise.resolve(new Response("", { status: 500 }));
      const answer = json({ updates: backend.updates });
      const held = backend.heldUpdates;
      if (held === null) return answer;
      return new Promise<Response>((resolve) => held.push(() => void answer.then(resolve)));
    }
    if (url.endsWith("/providers/codex-cli/update")) {
      return json({ status: "updated", bytes: null, total: null, version: "1.1.0", reason: null });
    }
    // The panel's cost and token read: no report, so the page shows only the limits.
    if (url.includes("/local/cli-usage/tokens")) {
      return Promise.resolve(new Response("{}", { status: 404 }));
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
      const lateCode = id === "codex" && backend.lateCodes > 0;
      if (lateCode) backend.lateCodes--;
      return json({
        status: "started",
        url: late ? null : `https://example.test/${id}`,
        user_code: id === "codex" && !late && !lateCode ? "ABCD-1234" : null,
        seconds_left: backend.loginSeconds,
      });
    }
    if (action === "login/code") {
      backend.codes.push((JSON.parse(String(init?.body)) as { code: string }).code);
      return json({ status: backend.codeWorks ? "sent" : "error" });
    }
    if (action === "logout") {
      backend.folders[id] = "signed_out";
      return json({ status: "signed_out" });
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
          (item) => (item.textContent === text || item.getAttribute("aria-label") === text) && !item.disabled,
        );
        assert.ok(target, `no enabled ${text} button`);
        await act(async () => target.click());
        await settle();
      },
      pick: async (cli) => {
        const menu = container.querySelector('[role="listbox"]');
        if (!menu) {
          // The menu gives way to a running setup; a later CLI joins through the store, as the tour's picks do.
          await act(async () => void setUpClis([cli]));
          await settle();
          return;
        }
        const press = (key: string) =>
          act(async () => {
            menu.dispatchEvent(new window.KeyboardEvent("keydown", { key, bubbles: true }));
          });
        for (let i = 0; i < 3 && menu.getAttribute("aria-activedescendant") !== `cli-terminal-${cli}`; i++)
          await press("ArrowDown");
        assert.equal(menu.getAttribute("aria-activedescendant"), `cli-terminal-${cli}`);
        await press("Enter");
        await settle();
      },
      key: async (key) => {
        const menu = container.querySelector('[role="listbox"]');
        assert.ok(menu, "no CLI menu");
        await act(async () => {
          menu.dispatchEvent(new window.KeyboardEvent("keydown", { key, bubbles: true }));
        });
        await settle();
      },
      poll: async () => {
        await act(async () => mock.timers.tick(SETUP_POLL_MS));
        await settle();
        await settle();
      },
      statuses: () => CLIS.map((cli) => setupStatusKey(readSetups()[cli])),
      // From the store: a failed CLI's line is hidden while the next CLI sets up.
      errors: () =>
        CLIS.map((cli) => {
          const { error } = readSetups()[cli];
          return error ? `localUsage.setup.error.${error}` : null;
        }),
      type: async (value) => {
        const input = container.querySelector<HTMLInputElement>("input");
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
    resetUpdatesForTests();
    for (const [name, descriptor] of Object.entries(saved)) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete (globalThis as Record<string, unknown>)[name];
    }
  }
}

// Radix picks its layout effect when it loads: with no document, a tooltip could never open here.
(globalThis as { document?: unknown }).document = new JSDOM("").window.document;
const { ACCOUNTS_CHANGED_EVENT } = await import("@/features/local-runtime");
const { CliTerminal, resetOpenedPagesForTests, setupStatusKey } = await import("./CliTerminal");
const { LocalCliUsagePanel } = await import("./LocalCliUsagePanel");
const { getLoginFolder, loadLoginFolders, readSetups, setUpClis } = await import("../hooks/use-local-cli-usage");
const { AccountInfo } = await import("./AccountInfo");
const { resetUpdatesForTests, runUpdate } = await import("../lib/update-store");
delete (globalThis as { document?: unknown }).document;

void describe("version checks", () => {
  const codex = (current: string): CliUpdate => ({
    id: "codex-cli",
    current,
    latest: current,
    status: "current",
    automatic: true,
    manual: null,
  });
  interface Steps extends Page {
    visit: (tab: string) => Promise<void>;
    /** Run a change outside React and let its reads answer. */
    run: (change: () => unknown) => Promise<void>;
  }
  const signIn = async ({ backend, poll }: Steps) => {
    backend.folders.codex = "signed_in";
    await poll();
  };
  const cases: Array<{
    name: string;
    folder?: Folder;
    before?: (backend: Backend) => void;
    steps?: (page: Steps) => Promise<void>;
    reads: number;
    version: string | null;
  }> = [
    { name: "a first visit checks once, and no version is an answer", reads: 1, version: null },
    {
      name: "repeat visits do not check again",
      steps: async ({ visit }) => {
        for (const tab of ["claude", "codex", "claude", "codex"]) await visit(tab);
      },
      reads: 1,
      version: null,
    },
    {
      name: "an install and its sign-in check once",
      folder: "not_installed",
      steps: async (page) => {
        page.backend.updates = [codex("1.0.0")];
        await page.run(() => void setUpClis(["codex"]));
        assert.equal(page.backend.updateReads, 2, "the end of the install checks");
        await signIn(page);
      },
      reads: 2,
      version: "1.0.0",
    },
    {
      name: "a sign-in to a CLI that the answer missed checks once",
      steps: async (page) => {
        await page.run(() => void setUpClis(["codex"]));
        assert.equal(page.backend.updateReads, 1);
        page.backend.updates = [codex("1.0.0")];
        await signIn(page);
      },
      reads: 2,
      version: "1.0.0",
    },
    {
      name: "a sign-in to a CLI with a known version does not check",
      before: (backend) => (backend.updates = [codex("1.0.0")]),
      steps: async (page) => {
        await page.run(() => void setUpClis(["codex"]));
        await signIn(page);
      },
      reads: 1,
      version: "1.0.0",
    },
    {
      name: "an update checks once",
      before: (backend) => (backend.updates = [codex("1.0.0")]),
      steps: async ({ backend, run }) => {
        backend.updates = [codex("1.1.0")];
        await run(() => runUpdate("codex-cli"));
      },
      reads: 2,
      version: "1.1.0",
    },
    {
      name: "a failed check is no answer, so the next visit checks",
      before: (backend) => (backend.updatesFail = true),
      steps: async ({ backend, visit }) => {
        Object.assign(backend, { updatesFail: false, updates: [codex("1.0.0")] });
        await visit("claude");
      },
      reads: 2,
      version: "1.0.0",
    },
    {
      name: "a late answer from before the install does not count",
      folder: "not_installed",
      before: (backend) => (backend.heldUpdates = []),
      steps: async (page) => {
        const { backend, run } = page;
        const old = backend.heldUpdates!;
        Object.assign(backend, { heldUpdates: null, updates: [codex("1.0.0")] });
        await run(() => void setUpClis(["codex"]));
        await run(() => old.forEach((release) => release()));
        await signIn(page);
      },
      reads: 2,
      version: "1.0.0",
    },
  ];
  for (const { name, folder = "signed_out", before, steps, reads, version } of cases) {
    void it(name, async () => {
      let show: (tab: string) => void = () => {};
      function Card() {
        const [tab, setTab] = React.useState("codex");
        show = setTab;
        return <AccountInfo tab={tab} account={null} />;
      }
      await withSetup(
        <Card />,
        { codex: folder },
        async (page) => {
          const { act } = await import("react");
          const { backend, container } = page;
          const run = async (change: () => unknown) => {
            await act(async () => void (await change()));
            await act(async () => {});
          };
          const visit = (tab: string) => run(() => show(tab));
          await steps?.({ ...page, run, visit });
          // The card shows the version with no visit after the change. "grok" never has one.
          await visit("codex");
          const icon = container.querySelector<HTMLElement>('[aria-label="localUsage.accountInfo"]')!;
          await act(async () => icon.focus());
          const values = [...document.querySelectorAll('[role="tooltip"] dd')].map((value) => value.textContent);
          assert.equal(values[2], version ?? "localUsage.valueUnknown");
          await visit("grok");
          await visit("codex");
          await visit("grok");
          assert.equal(backend.updateReads, reads);
        },
        before,
      );
    });
  }
});

void describe("CliTerminal menu", () => {
  void it("lists every CLI with its state, and starts no install or sign-in before a pick", async () => {
    await withSetup(
      <CliTerminal />,
      { codex: "not_installed", antigravity: "signed_in" },
      async ({ backend, statuses }) => {
        assert.deepEqual(statuses(), [
          "localUsage.setup.status.signed_out",
          "localUsage.setup.status.not_installed",
          "localUsage.setup.status.signed_in",
        ]);
        assert.deepEqual(backend.calls, []);
      },
    );
  });

  void it("loads the versions for the info cards itself, with one read for all rows", async () => {
    const entry = (id: string, current: string): CliUpdate => ({
      id,
      current,
      latest: current,
      status: "current",
      automatic: true,
      manual: null,
    });
    await withSetup(
      <CliTerminal />,
      { claude: "signed_in", codex: "signed_in" },
      async ({ backend, container }) => {
        assert.equal(backend.updateReads, 1);
        const { act } = await import("react");
        const icon = container.querySelector<HTMLElement>(
          '#cli-terminal-claude [aria-label="localUsage.accountInfo"]',
        )!;
        await act(async () => icon.focus());
        const values = [...document.querySelectorAll('[role="tooltip"] dd')].map((value) => value.textContent);
        assert.equal(values[2], "2.1.0");
      },
      (backend) => {
        backend.updates = [entry("claude-code", "2.1.0"), entry("codex-cli", "0.180.0")];
      },
    );
  });

  void it("keeps a connected CLI as a done row with its account info, and the arrows skip it", async () => {
    const picked: CliProvider[] = [];
    await withSetup(
      <CliTerminal onPick={(cli) => picked.push(cli)} />,
      { claude: "signed_in" },
      async ({ backend, key, container }) => {
        // The menu opens on the first CLI that is not signed in.
        assert.equal(
          container.querySelector("[role=listbox]")?.getAttribute("aria-activedescendant"),
          "cli-terminal-codex",
        );
        assert.ok(
          container.querySelector('#cli-terminal-claude [aria-label="localUsage.accountInfo"]'),
        );
        assert.ok(
          container.querySelector('#cli-terminal-codex [aria-label="localUsage.accountInfo"]') ===
            null,
        );
        for (const expected of ["antigravity", "codex", "antigravity"]) {
          await key("ArrowDown");
          assert.equal(container.querySelector("[role=listbox]")?.getAttribute("aria-activedescendant"), `cli-terminal-${expected}`);
        }
        await key("Enter");
        assert.deepEqual(picked, ["antigravity"]);
        assert.deepEqual(backend.calls, ["login antigravity"]);
      },
    );
  });

  void it("shows only the picked CLI while it signs in, and Escape brings the menu back", async () => {
    await withSetup(<CliTerminal autoConnect />, {}, async ({ backend, container, poll, key }) => {
      for (let turn = 0; turn < 5 && !container.querySelector("input"); turn += 1) await poll();
      assert.ok(container.querySelector("[role=listbox]") === null);
      assert.deepEqual(
        [...container.querySelectorAll("div[data-cli]")].map((item) =>
          item.getAttribute("data-cli"),
        ),
        ["claude"],
      );
      const { act } = await import("react");
      await act(async () => {
        window.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", cancelable: true }));
      });
      await poll();
      assert.ok(container.querySelector("[role=listbox]"), "the menu did not come back");
      assert.deepEqual(backend.calls, ["login claude", "logout claude"], "no other CLI starts on its own");
      backend.folders.claude = "signed_out";
      await key("ArrowDown");
      await key("Enter");
      await poll();
      assert.ok(backend.calls.includes("login codex"), "Codex can be picked after Escape");
    });
  });

  void it("Escape leaves the sign-in also when the focus is elsewhere in the dialog, and the dialog stays", async () => {
    await withSetup(
      <div role="dialog">
        <button type="button" id="outside" />
        <CliTerminal />
      </div>,
      {},
      async ({ backend, container, pick, poll }) => {
        await pick("claude");
        const { act } = await import("react");
        const outside = container.querySelector<HTMLElement>("#outside");
        let reached = false;
        const onDocument = () => {
          reached = true;
        };
        document.addEventListener("keydown", onDocument, true);
        await act(async () => {
          outside?.focus();
          outside?.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
        });
        document.removeEventListener("keydown", onDocument, true);
        assert.equal(reached, false, "the dialog must not see the Escape");
        await poll();
        assert.ok(container.querySelector("[role=listbox]"), "the menu did not come back");
        assert.deepEqual(backend.calls, ["login claude", "logout claude"]);
      },
    );
  });

  void it("ignores the mouse on the menu", async () => {
    await withSetup(<CliTerminal />, {}, async ({ backend, container }) => {
      const { act } = await import("react");
      await act(async () => container.querySelector<HTMLElement>("#cli-terminal-codex")?.click());
      assert.deepEqual(backend.calls, []);
    });
  });

  void it("starts the sign-in of a signed-out CLI at once when asked to", async () => {
    await withSetup(<CliTerminal clis={["claude"]} autoConnect />, {}, async ({ container, poll }) => {
      for (let turn = 0; turn < 5 && !container.querySelector("input"); turn += 1) await poll();
      assert.ok(container.querySelector("input"), "the sign-in did not start on its own");
    });
  });

  void it("installs and signs in the picked CLIs one after the other, with each one's output", async () => {
    await withSetup(
      <CliTerminal />,
      { claude: "not_installed" },
      async ({ backend, pick, poll, statuses, container }) => {
        await pick("claude");
        await pick("codex");
        // Claude installs and signs in first; Codex waits its turn.
        assert.deepEqual(backend.calls, ["install claude", "login claude"]);
        assert.deepEqual(statuses(), [
          "localUsage.setup.step.signing_in",
          "localUsage.setup.step.waiting",
          "localUsage.setup.status.signed_out",
        ]);
        const claude = container.querySelector('[data-cli="claude"]');
        assert.match(claude?.textContent ?? "", /localUsage\.terminal\.installed/);
        assert.match(claude?.textContent ?? "", /localUsage\.terminal\.browserWait/);
        assert.deepEqual(backend.opened, [], "the sign-in page never opens on its own");
        const open = claude?.querySelector<HTMLElement>(
          '[aria-label="localUsage.terminal.openPage"]',
        );
        assert.ok(open, "an action opens the sign-in page");
        assert.ok(
          container.ownerDocument.activeElement === open,
          "Enter opens the page: the action has focus",
        );
        assert.match(claude?.textContent ?? "", /localUsage\.terminal\.pressEnter/);
        await React.act(async () => open.click());
        assert.deepEqual(
          backend.opened,
          ["https://example.test/claude"],
          "the action opens the sign-in page",
        );
        assert.match(claude?.textContent ?? "", /localUsage\.terminal\.pageOpened/);
        assert.ok(
          container.ownerDocument.activeElement === container.querySelector("input"),
          "the code box takes focus next",
        );
        assert.ok(
          !claude?.textContent?.includes("https://example.test"),
          "the link text does not render",
        );
        assert.ok(
          container.querySelector("a[href]") === null,
          "no link to the sign-in page renders",
        );
        assert.ok(container.querySelector("input"), "Claude asks for the page's code");
        backend.folders.claude = "signed_in";
        await poll();
        assert.deepEqual(backend.calls, ["install claude", "login claude", "login codex"]);
        assert.equal(statuses()[0], "localUsage.setup.status.signed_in");
        assert.ok(
          container.querySelector('[data-cli="claude"]') === null,
          "only the CLI that signs in now shows",
        );
        // Codex shows its device code left to right, with a copy icon, and needs no code box.
        const code = container.querySelector("code");
        assert.equal(code?.textContent, "ABCD-1234");
        assert.equal(code?.closest("[dir]")?.getAttribute("dir"), "ltr");
        assert.ok(container.querySelector('[aria-label="localUsage.terminal.copyCode"]'));
        assert.ok(container.querySelector("input") === null);
        backend.folders.codex = "signed_in";
        await poll();
        assert.deepEqual(statuses().slice(0, 2), [
          "localUsage.setup.status.signed_in",
          "localUsage.setup.status.signed_in",
        ]);
        assert.ok(!backend.calls.some((call) => call.endsWith("antigravity")));
      },
    );
  });

  void it("shows no Done button after a CLI signed in", async () => {
    await withSetup(<CliTerminal />, {}, async ({ backend, pick, poll, container }) => {
      await pick("codex");
      backend.folders.codex = "signed_in";
      await poll();
      assert.doesNotMatch(container.innerHTML, /localUsage\.terminal\.done/);
    });
  });

  void it("goes on to the next CLI when one fails, and tries the failed one again", async () => {
    await withSetup(
      <CliTerminal />,
      { claude: "not_installed" },
      async ({ backend, pick, click, poll, statuses }) => {
        backend.installWorks = false;
        await pick("claude");
        await pick("codex");
        assert.deepEqual(statuses().slice(0, 2), ["localUsage.setup.step.failed", "localUsage.setup.step.signing_in"]);
        backend.folders.codex = "signed_in";
        await poll();
        backend.installWorks = true;
        await click("localUsage.setup.retry");
        assert.deepEqual(backend.calls, ["install claude", "login codex", "install claude", "login claude"]);
        backend.folders.claude = "signed_in";
        await poll();
        assert.equal(statuses()[0], "localUsage.setup.status.signed_in");
      },
    );
  });

  void it("sends the code from the vendor's page to the running sign-in, then clears the box", async () => {
    await withSetup(<CliTerminal />, {}, async ({ backend, pick, type, container }) => {
      await pick("claude");
      await type(" 123-abc ");
      assert.ok(container.querySelector("form button") === null, "Enter alone sends the code");
      const { act } = await import("react");
      await act(async () => {
        container.querySelector("form")?.dispatchEvent(new window.Event("submit", { bubbles: true, cancelable: true }));
      });
      assert.deepEqual(backend.codes, ["123-abc"]);
      assert.match(container.innerHTML, /localUsage\.terminal\.finishing/);
      assert.doesNotMatch(container.innerHTML, /localUsage\.terminal\.browserWait/);
      assert.equal(container.querySelector<HTMLInputElement>("input")?.value, "");
      assert.ok(!container.innerHTML.includes("123-abc"), "the code stays in the page");
    });
  });

  void it("clears the code box also when the backend does not take the code", async () => {
    await withSetup(<CliTerminal />, {}, async ({ backend, pick, type, container }) => {
      backend.codeWorks = false;
      await pick("claude");
      await type("456-def");
      assert.ok(container.querySelector("form button") === null, "Enter alone sends the code");
      const { act } = await import("react");
      await act(async () => {
        container.querySelector("form")?.dispatchEvent(new window.Event("submit", { bubbles: true, cancelable: true }));
      });
      assert.equal(container.querySelector<HTMLInputElement>("input")?.value, "");
      assert.match(container.innerHTML, /localUsage\.setup\.codeFailed/);
    });
  });

  void it("says that an install runs, and why a failed install failed, until the retry", async () => {
    await withSetup(
      <CliTerminal />,
      { claude: "not_installed", codex: "signed_in", antigravity: "signed_in" },
      async ({ backend, pick, click, container, errors }) => {
        backend.installWorks = false;
        await pick("claude");
        assert.deepEqual(errors(), ["localUsage.setup.error.install", null, null]);
        backend.installWorks = true;
        backend.installHangs = true;
        await click("localUsage.setup.retry");
        assert.match(container.innerHTML, /localUsage\.setup\.installHint/);
        assert.deepEqual(errors(), [null, null, null], "the retry clears the old error");
      },
    );
  });

  void it("names the failure: a check, a sign-in that ended, or one whose time ran out", async () => {
    await withSetup(<CliTerminal />, { claude: "error" }, async ({ backend, pick, poll, errors }) => {
      backend.loginSeconds = 0;
      for (const cli of CLIS) await pick(cli);
      // Claude's check fails; Codex's sign-in is still running when its time ends.
      await poll();
      assert.deepEqual(errors().slice(0, 2), ["localUsage.setup.error.check", "localUsage.setup.error.timeout"]);
      backend.folders.antigravity = "signed_out";
      // Antigravity's sign-in ends with the folder still signed out.
      await poll();
      assert.equal(errors()[2], "localUsage.setup.error.sign_in");
    });
  });
});

void describe("CliTerminal edge cases", () => {
  void it("fails a sign-in whose time runs out, then goes on to the next CLI", async () => {
    await withSetup(<CliTerminal />, {}, async ({ backend, pick, poll, statuses }) => {
      backend.loginSeconds = 0;
      await pick("claude");
      await pick("codex");
      await poll();
      assert.equal(statuses()[0], "localUsage.setup.step.failed");
      assert.deepEqual(backend.calls, ["login claude", "login codex"]);
    });
  });

  void it("adds a later request to the running queue once", async () => {
    await withSetup(<CliTerminal />, {}, async ({ backend, pick, poll }) => {
      await pick("claude");
      const { act } = await import("react");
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
    await withSetup(<CliTerminal />, {}, async ({ backend, pick, poll, statuses }) => {
      await pick("claude");
      backend.folderErrors.claude = 1;
      await poll();
      assert.equal(statuses()[0], "localUsage.setup.step.signing_in");
      backend.folders.claude = "signed_in";
      await poll();
      assert.equal(statuses()[0], "localUsage.setup.status.signed_in");
    });
  });

  void it("fails the sign-in after three failed reads in a row", async () => {
    await withSetup(<CliTerminal />, {}, async ({ backend, pick, poll, statuses }) => {
      await pick("claude");
      backend.folderErrors.claude = 3;
      await poll();
      await poll();
      assert.equal(statuses()[0], "localUsage.setup.step.signing_in");
      await poll();
      assert.equal(statuses()[0], "localUsage.setup.step.failed");
    });
  });

  void it("asks again for a sign-in URL that comes late", async () => {
    await withSetup(<CliTerminal />, {}, async ({ backend, pick, poll, container }) => {
      backend.lateUrls = 1;
      await pick("claude");
      assert.deepEqual(backend.opened, []);
      assert.match(container.innerHTML, /localUsage\.terminal\.starting/);
      await poll();
      assert.deepEqual(backend.opened, []);
      assert.ok(
        container.querySelector('[aria-label="localUsage.terminal.openPage"]'),
        "the late URL can open",
      );
      assert.deepEqual(backend.calls, ["login claude", "login claude"]);
      await poll();
      assert.deepEqual(backend.calls, ["login claude", "login claude"]);
    });
  });

  void it("waits for a Codex code that comes after its URL, then focuses the open button", async () => {
    await withSetup(<CliTerminal />, {}, async ({ backend, pick, poll, container }) => {
      backend.lateCodes = 1;
      await pick("codex");
      assert.match(container.innerHTML, /localUsage\.terminal\.starting/);
      assert.doesNotMatch(container.innerHTML, /localUsage\.terminal\.pressEnter/);
      await poll();
      assert.match(container.innerHTML, /localUsage\.terminal\.pressEnter/);
      const open = container.querySelector('[aria-label="localUsage.terminal.openPage"]');
      assert.ok(open !== null && document.activeElement === open, "Enter opens the page");
    });
  });

  void it("does not start a new sign-in when the one with no URL ended", async () => {
    await withSetup(<CliTerminal />, {}, async ({ backend, pick, poll, statuses }) => {
      backend.lateUrls = 1;
      await pick("claude");
      backend.folders.claude = "signed_out";
      await poll();
      assert.equal(statuses()[0], "localUsage.setup.step.failed");
      assert.deepEqual(backend.calls, ["login claude"]);
    });
  });

  void it("reads each folder once when the first-start question and the Usage panel mount together", async () => {
    await withSetup(
      <>
        <CliTerminal />
        <CliTerminal clis={["claude"]} />
      </>,
      {},
      async ({ backend }) => {
        assert.deepEqual([...backend.folderReads].sort(), [...CLIS].sort());
      },
    );
  });

  void it("does not read the folder of a CLI whose setup runs", async () => {
    await withSetup(
      <CliTerminal />,
      { claude: "not_installed" },
      async ({ backend, pick, statuses }) => {
        backend.installHangs = true;
        await pick("claude");
        await pick("codex");
        assert.deepEqual(statuses().slice(0, 2), ["localUsage.setup.step.installing", "localUsage.setup.step.waiting"]);
        backend.folderReads = [];
        await loadLoginFolders();
        assert.deepEqual(backend.folderReads, ["antigravity"]);
      },
    );
  });

  void it("reads a folder again until a sign-in from elsewhere ends", async () => {
    await withSetup(<CliTerminal />, { claude: "signing_in" }, async ({ backend, poll, statuses }) => {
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
});

void describe("loadLoginFolders", () => {
  void it("reads again after a running read when the caller knows of a change, so a sign-out during it shows", async () => {
    await withSetup(<CliTerminal />, { claude: "signed_in" }, async ({ backend, statuses }) => {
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
    });
  });
});

// The limit card in an open chat offers accounts by their sign-in state, and only this event makes it ask again.
void describe("The account event of the CLI's own account", () => {
  void it("goes out once when a sign-in ends, and not for a CLI that was signed in already", async () => {
    await withSetup(<CliTerminal clis={["claude"]} />, {}, async ({ backend, click, poll }) => {
      await click("localUsage.terminal.connect");
      await poll();
      assert.equal(backend.accountEvents, 0, "the sign-in still runs");
      backend.folders.claude = "signed_in";
      for (let turn = 0; turn < 3; turn += 1) await poll();
      assert.equal(readSetups().claude.step, "done");
      assert.equal(backend.accountEvents, 1);
      const { act } = await import("react");
      await act(async () => {
        await setUpClis(["claude"]);
        await loadLoginFolders();
      });
      assert.equal(backend.accountEvents, 1, "no new sign-in");
    });
  });

  void it("goes out once when a sign-in from before a page reload ends", async () => {
    await withSetup(<CliTerminal />, { claude: "signing_in", codex: "signed_in" }, async ({ backend, poll }) => {
      await poll();
      assert.equal(backend.accountEvents, 0);
      backend.folders.claude = "signed_in";
      for (let turn = 0; turn < 3; turn += 1) await poll();
      assert.equal(readSetups().claude.folder, "signed_in");
      assert.equal(backend.accountEvents, 1);
    });
  });

  void it("goes out once when a sign-in ended between a page reload and the first read", async () => {
    await withSetup(<CliTerminal clis={["claude"]} />, { codex: "signed_in" }, async ({ backend, click, poll }) => {
      await click("localUsage.terminal.connect");
      await poll();
      const { act } = await import("react");
      const reloadPage = () =>
        act(async () => {
          resetSetupsForTests();
          await loadLoginFolders();
        });
      backend.folders.claude = "signed_in";
      await reloadPage();
      assert.equal(readSetups().claude.folder, "signed_in");
      assert.equal(backend.accountEvents, 1);
      await reloadPage();
      assert.equal(backend.accountEvents, 1, "the next page load has no open sign-in");
    });
  });

  void it("does not go out on the first load of accounts that were signed in already", async () => {
    const folders = { claude: "signed_in", codex: "signed_in", antigravity: "signed_in" } as const;
    await withSetup(<LocalCliUsagePanel />, folders, async ({ backend, poll }) => {
      for (let turn = 0; turn < 2; turn += 1) await poll();
      await loadLoginFolders();
      assert.deepEqual(CLIS.map((cli) => readSetups()[cli].folder), ["signed_in", "signed_in", "signed_in"]);
      assert.equal(backend.accountEvents, 0);
    });
  });

  void it("does not go out when the user leaves a sign-in", async () => {
    await withSetup(<CliTerminal autoConnect />, {}, async ({ backend, poll }) => {
      await poll();
      const { act } = await import("react");
      await act(async () => {
        window.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", cancelable: true }));
      });
      for (let turn = 0; turn < 2; turn += 1) await poll();
      assert.deepEqual(backend.calls, ["login claude", "logout claude"]);
      assert.equal(backend.accountEvents, 0);
    });
  });

  void it("goes out when the user leaves a sign-in that another screen already read as signed in", async () => {
    await withSetup(<CliTerminal autoConnect />, {}, async ({ backend, poll }) => {
      await poll();
      const { act } = await import("react");
      backend.folders.claude = "signed_in";
      await act(async () => void (await getLoginFolder("claude")));
      assert.equal(backend.accountEvents, 1);
      await act(async () => {
        window.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", cancelable: true }));
      });
      assert.deepEqual(backend.calls, ["login claude", "logout claude"]);
      assert.equal(backend.accountEvents, 2);
    });
  });

  void it("goes out once when the Usage panel signs the CLI out", async () => {
    await withSetup(<LocalCliUsagePanel />, { claude: "signed_in" }, async ({ backend, click, poll }) => {
      assert.equal(backend.accountEvents, 0);
      await click("localUsage.signOut");
      for (let turn = 0; turn < 3; turn += 1) await poll();
      assert.deepEqual(backend.calls, ["logout claude"]);
      assert.equal(backend.accountEvents, 1);
    });
  });
});

void describe("CliTerminal for one CLI", () => {
  void it("says what the folder shows, and connects on the click", async () => {
    await withSetup(
      <CliTerminal clis={["codex"]} />,
      { codex: "not_installed" },
      async ({ backend, container, click }) => {
        assert.ok(container.querySelector("[role=listbox]") === null);
        assert.match(container.innerHTML, /localUsage\.terminal\.notInstalled/);
        await click("localUsage.terminal.connect");
        assert.deepEqual(backend.calls, ["install codex", "login codex"]);
      },
    );
  });

  void it("offers a retry when the folder read fails", async () => {
    await withSetup(<CliTerminal clis={["claude"]} />, { claude: "error" }, async ({ container }) => {
      assert.match(container.innerHTML, /localUsage\.setup\.error\.check/);
      assert.ok([...container.querySelectorAll("button")].some((item) => item.getAttribute("aria-label") === "localUsage.setup.retry"));
    });
  });

  void it("shows the connect line again when the CLI signs out after its setup", async () => {
    await withSetup(<CliTerminal clis={["claude"]} />, {}, async ({ backend, click, poll, container }) => {
      await click("localUsage.terminal.connect");
      backend.folders.claude = "signed_in";
      await poll();
      assert.match(container.innerHTML, /localUsage\.terminal\.signedIn/);
      backend.folders.claude = "signed_out";
      const { act } = await import("react");
      await act(async () => loadLoginFolders());
      assert.ok([...container.querySelectorAll("button")].some((item) => item.getAttribute("aria-label") === "localUsage.terminal.connect"));
    });
  });
});

void describe("CliTerminal in the Usage panel", () => {
  const progressbars = (container: HTMLElement) =>
    container.querySelectorAll('[role="progressbar"]').length;
  const terminal = (container: HTMLElement) =>
    container.querySelector('[aria-label="localUsage.terminal.label"]');

  void it("hides the usage while a CLI connects, and shows it once the CLI is done", async () => {
    await withSetup(
      <LocalCliUsagePanel />,
      { claude: "signed_in", antigravity: "signed_in" },
      async ({ backend, container, poll }) => {
        assert.ok(container.querySelector('[data-setup="cli-subscriptions"]'), "no tour anchor");
        // Claude Code is signed in, so its tab shows usage.
        assert.equal(progressbars(container), 1);
        assert.equal(terminal(container), null);
        // A connect that starts elsewhere (the first-start question) brings Codex's tab to the front.
        const { act } = await import("react");
        await act(async () => {
          void setUpClis(["codex"]);
        });
        await act(async () => {});
        assert.equal(
          container
            .querySelector('[role="radio"][aria-checked="true"]')
            ?.getAttribute("aria-label")
            ?.startsWith("subscription.cli.codex"),
          true,
        );
        assert.ok(terminal(container), "the terminal shows while Codex connects");
        assert.equal(progressbars(container), 0, "no usage shows while Codex connects");
        assert.match(container.innerHTML, /ABCD-1234/);
        const before = backend.usageReads;
        backend.folders.codex = "signed_in";
        await poll();
        await act(async () => {});
        assert.ok(backend.usageReads > before, "no usage read after the sign-in");
        assert.equal(terminal(container), null);
        assert.equal(progressbars(container), 1, "Codex's usage shows once it is done");
      },
    );
  });

  void it("shows the menu after a sign-out, and starts no other CLI on its own", async () => {
    await withSetup(<LocalCliUsagePanel />, { claude: "signed_in" }, async ({ backend, container, click, poll }) => {
      assert.equal(progressbars(container), 1);
      await click("localUsage.signOut");
      for (let turn = 0; turn < 3; turn += 1) await poll();
      assert.ok(container.querySelector("[role=listbox]"), "the menu does not show");
      assert.ok(container.querySelector('#cli-terminal-claude[aria-disabled="false"]'), "Claude Code cannot be picked again");
      assert.deepEqual(backend.calls, ["logout claude"], "no sign-in starts on its own");
    });
  });

  for (const status of ["unknown", "unavailable"] as const) {
    void it(`leaves the terminal after a sign-in whose usage read is ${status}`, async () => {
      await withSetup(
        <LocalCliUsagePanel />,
        { claude: "signed_in", antigravity: "signed_in" },
        async ({ backend, container, poll }) => {
          const { act } = await import("react");
          await act(async () => {
            void setUpClis(["codex"]);
          });
          await act(async () => {});
          assert.ok(terminal(container));
          backend.signedInQuota = status;
          backend.folders.codex = "signed_in";
          await poll();
          await act(async () => {});
          assert.equal(terminal(container), null);
          assert.doesNotMatch(container.innerHTML, /localUsage\.terminal\.reading/);
          assert.match(container.innerHTML, new RegExp(`localUsage\\.${status}`));
        },
      );
    });
  }

  void it("does not queue a tab's sign-in behind another tab's sign-in, and a connect leaves that one", async () => {
    await withSetup(
      <LocalCliUsagePanel />,
      { claude: "signed_in" },
      async ({ backend, container, click, poll }) => {
        const { act } = await import("react");
        const tab = (cli: CliProvider) =>
          act(async () =>
            container
              .querySelector<HTMLElement>(`[role="radio"][aria-label^="subscription.cli.${cli}"]`)
              ?.click(),
          );
        await tab("codex");
        await poll();
        assert.deepEqual(backend.calls, ["login codex"]);
        await tab("antigravity");
        for (let turn = 0; turn < 3; turn += 1) await poll();
        assert.doesNotMatch(container.innerHTML, /localUsage\.terminal\.waiting/);
        assert.deepEqual(
          backend.calls,
          ["login codex"],
          "the tab does not start its own sign-in behind Codex's",
        );
        await click("localUsage.terminal.connect");
        for (let turn = 0; turn < 2; turn += 1) await poll();
        assert.deepEqual(backend.calls, ["login codex", "logout codex", "login antigravity"]);
        assert.doesNotMatch(container.innerHTML, /localUsage\.terminal\.waiting/);
        assert.equal(readSetups().antigravity.step, "signing_in");
      },
    );
  });

  void it("shows only a terminal, with no tabs, and starts the first sign-in at once when no CLI is connected", async () => {
    await withSetup(<LocalCliUsagePanel />, {}, async ({ backend, container, poll }) => {
      for (let turn = 0; turn < 5 && backend.calls.length === 0; turn += 1) await poll();
      assert.ok(terminal(container));
      assert.equal(container.querySelector('[role="radiogroup"]'), null);
      assert.equal(progressbars(container), 0);
      assert.deepEqual(backend.calls, ["login claude"]);
    });
  });

  void it("keeps a monospace font with the default code font and with a picked one", async () => {
    await withSetup(<LocalCliUsagePanel />, {}, async ({ container }) => {
      const frame = terminal(container) as HTMLElement;
      assert.ok(frame.classList.contains("font-mono"));
      assert.equal(frame.style.fontFamily, "", "an empty setting leaves the class in charge");
      try {
        await React.act(async () => setCodeAppearance({ font: "Fira Code" }));
        assert.match(frame.style.fontFamily, /Fira Code.*, var\(--font-mono\)$/);
      } finally {
        await React.act(async () => setCodeAppearance({ font: "" }));
      }
    });
  });
});
