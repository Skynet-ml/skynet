/*
 * node --test cannot load .tsx, so run it from frontend/ through jiti:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, before, describe, it, mock } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { JSDOM } from "jsdom";

import { ApiError } from "@/shared/lib/api";
import { rememberLayout, resetLayoutHintsForTests } from "@/shared/lib/layout-hint";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { setClientLocale } from "@/shared/lib/runtime-locale";
import { setServerMessages } from "@/shared/lib/runtime-messages";

// The picker's skeleton imports a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { RepoLookupError, RepoPicker, githubRepoPath, isOtherHostUrl, pastedRepoPath } = await import("./RepoPicker");

const HEBREW = /[֐-׿]/;
const otherHost = new ApiError("connectors.other_repo_host", {
  status: 400,
  code: "connectors.other_repo_host",
  params: { host: "gitlab.example.com", expected: "gitlab.com" },
});

// userErrorMessage logs the raw error; keep the test output clean.
console.error = () => {};

void describe("RepoLookupError", () => {
  void it("names the other host in English", () => {
    setClientLocale("en");
    setServerMessages(buildActiveCatalog("en"), "en");
    const html = renderToStaticMarkup(<RepoLookupError error={otherHost} />);
    assert.match(html, /role="alert"/);
    assert.match(html, /gitlab\.example\.com is not gitlab\.com/);
    assert.doesNotMatch(html, HEBREW);
    assert.doesNotMatch(html, /connectors\.other_repo_host/);
  });

  void it("names the other host in Hebrew, in a dir=auto block", () => {
    setClientLocale("he");
    setServerMessages(buildActiveCatalog("he"), "he");
    const html = renderToStaticMarkup(<RepoLookupError error={otherHost} />);
    assert.match(html, HEBREW);
    assert.match(html, /<div class="break-words" dir="auto">[֐-׿]/);
    assert.match(html, /gitlab\.example\.com/);
    assert.doesNotMatch(html, /connectors\.other_repo_host/);
  });

  void it("falls back to generic copy for an error with no code", () => {
    setClientLocale("en");
    const html = renderToStaticMarkup(<RepoLookupError error={new Error("socket hang up")} />);
    assert.doesNotMatch(html, /socket hang up/);
  });
});

// SKY-1239: the Mac picker takes a typed or pasted GitHub repository when its git cannot list.
void describe("githubRepoPath", () => {
  void it("reads owner/name, GitHub web URLs and clone addresses", () => {
    assert.equal(githubRepoPath("octo/app"), "octo/app");
    assert.equal(githubRepoPath("https://github.com/octo/app"), "octo/app");
    assert.equal(githubRepoPath("https://www.github.com/octo/app.git"), "octo/app");
    assert.equal(githubRepoPath("https://github.com/octo/app/tree/main/src"), "octo/app");
    assert.equal(githubRepoPath("git@github.com:octo/app.git"), "octo/app");
  });

  void it("refuses other hosts and text that is no repository", () => {
    assert.equal(githubRepoPath("https://gitlab.com/octo/app"), null);
    assert.equal(githubRepoPath("git@gitlab.com:octo/app.git"), null);
    assert.equal(githubRepoPath("https://github.com/octo"), null);
    assert.equal(githubRepoPath("octo"), null);
    assert.equal(githubRepoPath("not a url://x"), null);
  });
});

void describe("pastedRepoPath", () => {
  void it("reads GitLab web, clone and page URLs as the server does", () => {
    assert.equal(pastedRepoPath("https://gitlab.com/Group/Sub/Bot.git/", "gitlab"), "group/sub/bot");
    assert.equal(pastedRepoPath("https://gitlab.com/group/bot/-/tree/main", "gitlab"), "group/bot");
    assert.equal(pastedRepoPath("git@gitlab.com:group/bot.git", "gitlab"), "group/bot");
  });

  void it("drops an older GitLab page path that has no /-/", () => {
    assert.equal(pastedRepoPath("https://gitlab.com/g/p/tree/main", "gitlab"), "g/p");
    assert.equal(pastedRepoPath("https://gitlab.com/g/sub/p/blob/main/src/a.py", "gitlab"), "g/sub/p");
    assert.equal(pastedRepoPath("https://gitlab.com/g/p/commits/feature/x", "gitlab"), "g/p");
    assert.equal(pastedRepoPath("https://gitlab.com/g/p/merge_requests/3", "gitlab"), "g/p");
    assert.equal(pastedRepoPath("https://gitlab.com/tree/blob", "gitlab"), "tree/blob");
    assert.equal(pastedRepoPath("https://gitlab.com/g/tree/p", "gitlab"), "g/tree/p");
  });

  void it("leaves plain paths and GitHub alone", () => {
    assert.equal(pastedRepoPath("group/bot", "gitlab"), null);
    assert.equal(pastedRepoPath("https://github.com/o/r", "github"), null);
  });
});

void describe("isOtherHostUrl", () => {
  void it("flags a self-managed server and accepts the cloud host with or without www", () => {
    assert.equal(isOtherHostUrl("https://gitlab.example.com/group/bot", "gitlab"), true);
    assert.equal(isOtherHostUrl("git@gitlab.example.com:group/bot.git", "gitlab"), true);
    assert.equal(isOtherHostUrl("https://github.com/team/bot", "gitlab"), true);
    assert.equal(isOtherHostUrl("https://GitLab.com:443/group/bot", "gitlab"), false);
    assert.equal(isOtherHostUrl("https://www.gitlab.com/group/bot", "gitlab"), false);
    assert.equal(isOtherHostUrl("group/bot", "gitlab"), false);
    assert.equal(isOtherHostUrl("https://example.com/o/r", "github"), false);
  });
});

const BOT = {
  full_name: "group/bot",
  private: false,
  description: null,
  default_branch: "main",
  updated_at: null,
};

type Reply = { status: number; body: unknown };
type Answer = (path: string, search: string) => Reply | Promise<Reply>;

// One DOM for every mounted picker; each test sets ``answer`` for the API.
void describe("RepoPicker in a DOM", () => {
  const dom = new JSDOM("<!doctype html><html><body></body></html>", {
    url: "https://example.test/",
    pretendToBeVisual: true,
  });
  const calls: string[] = [];
  let answer: Answer = () => ({ status: 500, body: {} });

  before(() => {
    Object.assign(globalThis, {
      window: dom.window,
      self: dom.window,
      document: dom.window.document,
      HTMLElement: dom.window.HTMLElement,
      HTMLInputElement: dom.window.HTMLInputElement,
      Element: dom.window.Element,
      Node: dom.window.Node,
      Event: dom.window.Event,
      MouseEvent: dom.window.MouseEvent,
      getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
      requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
      cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
      IS_REACT_ACT_ENVIRONMENT: true,
    });
    Object.defineProperty(globalThis, "navigator", {
      configurable: true,
      value: dom.window.navigator,
    });
    (dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
      buildActiveCatalog("en");
    globalThis.fetch = (async (input: RequestInfo | URL) => {
      const url = new URL(String(input), "https://api.example.test");
      const search = url.searchParams.get("search") ?? "";
      calls.push(`${url.pathname}?${search}`);
      const { status, body } = await answer(url.pathname, search);
      return new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;
  });

  after(() => dom.window.close());

  /** Mount a picker in a tooltip provider, let its list load, and return its container. */
  async function mountPicker(host: "github" | "gitlab", value: string) {
    setClientLocale("en");
    const { createRoot } = await import("react-dom/client");
    const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    await React.act(async () => {
      root.render(
        <TooltipProvider>
          <RepoPicker value={value} onPick={() => {}} host={host} />
        </TooltipProvider>,
      );
    });
    await React.act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    const unmount = async () => {
      await React.act(async () => root.unmount());
      container.remove();
    };
    return { container, unmount };
  }

  const OWNER_REPO = {
    full_name: "owner/repo",
    private: true,
    description: "A bot that sorts mail",
    language: "Python",
    default_branch: "main",
    updated_at: null,
    pushed_at: null,
  };

  void it("opens a listed repository on its own host in a new tab", async () => {
    answer = () => ({ status: 200, body: { repositories: [OWNER_REPO] } });
    const cases = [
      ["github", "https://github.com/owner/repo", "GitHub"],
      ["gitlab", "https://gitlab.com/owner/repo", "GitLab"],
    ] as const;
    for (const [host, href, name] of cases) {
      const { container, unmount } = await mountPicker(host, "");
      try {
        const link = container.querySelector("li a[href]");
        assert.ok(link, `no link for ${host}`);
        assert.equal(link.getAttribute("href"), href);
        assert.equal(link.getAttribute("target"), "_blank");
        assert.equal(link.getAttribute("rel"), "noopener noreferrer");
        assert.match(link.getAttribute("aria-label") ?? "", new RegExp(`${name}: owner/repo`));
      } finally {
        await unmount();
      }
    }
  });

  void it("shows only the name and a pencil on the chosen repository card", async () => {
    answer = () => ({ status: 200, body: { repositories: [OWNER_REPO] } });
    const { container, unmount } = await mountPicker("github", "owner/repo");
    try {
      const text = container.textContent ?? "";
      assert.match(text, /owner\/repo/);
      assert.equal(container.querySelector("a"), null, "the chosen card has a link");
      const buttons = container.querySelectorAll("button");
      assert.equal(buttons.length, 1);
      assert.equal(
        buttons[0]!.getAttribute("aria-label"),
        buildActiveCatalog("en")["submit.blackbox.repo.change"],
      );
      assert.doesNotMatch(text, /A bot that sorts mail/);
      assert.doesNotMatch(text, /Python/);
      assert.doesNotMatch(text, /Private|Public/);
    } finally {
      await unmount();
    }
  });

  void it("draws the empty box as a bone when the last list was empty", async () => {
    setClientLocale("en");
    rememberLayout("submit:repos:gitlab", 0);
    const { createRoot } = await import("react-dom/client");
    const container = document.createElement("div");
    const root = createRoot(container);
    try {
      // The list request starts in this render and answers after it.
      React.act(() => root.render(<RepoPicker value="" onPick={() => {}} host="gitlab" />));
      const box = container.querySelector('[role="status"] .border-dashed');
      assert.equal(box?.textContent, buildActiveCatalog("en")["submit.blackbox.repo.repos_empty"]);
    } finally {
      await React.act(async () => root.unmount());
      resetLayoutHintsForTests();
    }
  });

  /** Mount a picker, optionally type ``typed`` into its search, and return its text. */
  async function render(host: "gitlab", typed?: string): Promise<string> {
    setClientLocale("en");
    calls.length = 0;
    const { createRoot } = await import("react-dom/client");
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await React.act(async () => {
        root.render(<RepoPicker value="" onPick={() => {}} host={host} />);
      });
      if (typed !== undefined) {
        const input = container.querySelector("input");
        assert.ok(input);
        const setValue = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
        await React.act(async () => {
          setValue.call(input, typed);
          input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
        });
        // Past LOOKUP_DELAY_MS, so the typed lookup has answered.
        await React.act(async () => {
          await new Promise((resolve) => setTimeout(resolve, 500));
        });
      }
      return container.textContent ?? "";
    } finally {
      await React.act(async () => root.unmount());
      container.remove();
    }
  }

  // Pins today's behavior so the reconnect follow-up can change it on purpose.
  void it("shows the generic failed row with Try again after a 409 connectors.expired", async () => {
    answer = () => ({
      status: 409,
      body: { detail: "connectors.expired", code: "connectors.expired", params: { provider: "GitLab" } },
    });
    const text = await render("gitlab");
    assert.deepEqual(calls, ["/connectors/gitlab/repos?"]);
    assert.match(text, /Couldn't load your repositories\./);
    assert.match(text, /Try again/);
    assert.doesNotMatch(text, /reconnect/i);
    assert.doesNotMatch(text, /connectors\.expired/);
  });

  // An outage or a limit during the token refresh reaches the picker with these codes, not as "expired".
  for (const [status, code] of [
    [502, "connectors.unreachable"],
    [429, "connectors.rate_limited"],
  ] as const) {
    void it(`asks GitHub once and offers no reconnect after ${code}`, async () => {
      answer = () => ({ status, body: { detail: code, code, params: { provider: "GitHub" } } });
      calls.length = 0;
      const { container, unmount } = await mountPicker("github", "");
      try {
        // Long enough for a retry on a timer to show.
        await React.act(async () => {
          await new Promise((resolve) => setTimeout(resolve, 1000));
        });
        const text = container.textContent ?? "";
        assert.deepEqual(calls, ["/connectors/github/repos?"]);
        assert.match(text, /Couldn't load your repositories\./);
        assert.match(text, /Try again/);
        assert.doesNotMatch(text, /reconnect|expired/i);
      } finally {
        await unmount();
      }
    });
  }

  void it("offers the repository of a pasted gitlab.com URL", async () => {
    answer = (_path, search) => ({ status: 200, body: { repositories: search ? [BOT] : [] } });
    const url = "https://gitlab.com/group/bot.git";
    const text = await render("gitlab", url);
    assert.deepEqual(calls, ["/connectors/gitlab/repos?", `/connectors/gitlab/repos?${url}`]);
    assert.match(text, /group\/bot/);
    assert.doesNotMatch(text, /No repositories match/);
  });

  void it("names the other host for a pasted self-managed GitLab URL", async () => {
    answer = (_path, search) =>
      search
        ? {
            status: 400,
            body: {
              detail: "connectors.other_repo_host",
              code: "connectors.other_repo_host",
              params: { provider: "GitLab", host: "gitlab.example.com", expected: "gitlab.com" },
            },
          }
        : { status: 200, body: { repositories: [] } };
    const text = await render("gitlab", "https://gitlab.example.com/team/bot");
    assert.match(text, /gitlab\.example\.com is not gitlab\.com/);
    assert.doesNotMatch(text, /No repositories match/);
  });

  // The account lists group/bot on gitlab.com; the pasted URL names another server.
  void it("does not offer a listed repository for a self-managed URL with the same path", async () => {
    answer = (_path, search) =>
      search
        ? {
            status: 400,
            body: {
              detail: "connectors.other_repo_host",
              code: "connectors.other_repo_host",
              params: { provider: "GitLab", host: "gitlab.example.com", expected: "gitlab.com" },
            },
          }
        : { status: 200, body: { repositories: [BOT] } };
    const text = await render("gitlab", "https://gitlab.example.com/group/bot");
    assert.match(text, /gitlab\.example\.com is not gitlab\.com/);
    assert.doesNotMatch(text, /group\/bot/);
    assert.doesNotMatch(text, /No repositories match/);
  });

  void it("names GitLab, not GitHub, while it looks up a typed path", async () => {
    answer = (_path, search) =>
      search ? new Promise(() => {}) : { status: 200, body: { repositories: [] } };
    const text = await render("gitlab", "team/missing");
    assert.match(text, /Looking for that repository on GitLab/);
    assert.doesNotMatch(text, /GitHub/);
  });

  void it("shows the lookup's wait outside the status, and only a good lookup teaches its time", async () => {
    const { expectedWait } = await import("@/shared/lib/wait-estimate");
    Object.assign(globalThis, { localStorage: dom.window.localStorage });
    dom.window.localStorage.clear();
    resetLayoutHintsForTests();
    let now = 0;
    const clock = mock.method(performance, "now", () => now);
    const settle = (ms: number) =>
      React.act(async () => {
        await new Promise((resolve) => setTimeout(resolve, ms));
      });
    try {
      for (const [status, learned] of [
        [500, null],
        [200, 6000],
      ] as const) {
        let reply = () => {};
        answer = (_path, search) =>
          search
            ? new Promise((resolve) => {
                reply = () => resolve({ status, body: { repositories: [] } });
              })
            : { status: 200, body: { repositories: [] } };
        const { container, unmount } = await mountPicker("gitlab", "");
        try {
          const input = container.querySelector("input")!;
          const setValue = Object.getOwnPropertyDescriptor(
            dom.window.HTMLInputElement.prototype,
            "value",
          )!.set!;
          await React.act(async () => {
            setValue.call(input, "team/missing");
            input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
          });
          now += 6000;
          await settle(700);
          const line = container.querySelector('[role="progressbar"]');
          assert.ok(line, "the lookup shows no wait line");
          assert.equal(line.closest('[role="status"]'), null);
          reply();
          await settle(20);
          assert.equal(container.querySelector('[role="progressbar"]'), null);
          assert.equal(expectedWait("submit-repo-lookup:gitlab"), learned, `status ${status}`);
        } finally {
          await unmount();
        }
      }
    } finally {
      clock.mock.restore();
    }
  });

  void it("says that nothing matches after the lookup finds no repository", async () => {
    answer = () => ({ status: 200, body: { repositories: [] } });
    const text = await render("gitlab", "team/missing");
    assert.match(text, /No repositories match/);
    assert.doesNotMatch(text, /Looking for that repository/);
  });
});
