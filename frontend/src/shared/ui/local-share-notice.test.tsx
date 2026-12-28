/*
 * node --test cannot load .tsx, so this runs through jiti (local-share-notice.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { msg } from "@/shared/lib/messages";
import { setServerMessages } from "@/shared/lib/runtime-messages";
import { hostedSignInUrl, shareLinkUrl } from "@/shared/lib/share-link";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { LocalShareNotice, LocalVisibilityStatus } = await import("./local-share-notice");
const { linkState } = await import("@/shared/hooks/use-linked-account");

void describe("LocalShareNotice", () => {
  void it("asks for a hosted account, offers sign-in, and shows no share link", () => {
    setServerMessages(buildActiveCatalog("en"), "en");
    const html = renderToStaticMarkup(<LocalShareNotice kind="chat" link="unlinked" />);
    assert.match(html, /Sign in to a hosted account to share/);
    const links = [...html.matchAll(/<a\s[^>]*href="([^"]*)"[^>]*>(.*?)<\/a>/gs)];
    assert.equal(links.length, 1);
    const [tag = "", href, label = ""] = links[0] ?? [];
    assert.equal(href, "https://skynetml.com/login");
    assert.match(label, /Sign in on the web/);
    assert.match(tag, /target="_blank"/);
    assert.match(tag, /rel="noopener noreferrer"/);
    assert.doesNotMatch(html, /127\.0\.0\.1|localhost|\/share\//);
    assert.doesNotMatch(html, /<input/);
  });

  void it("tells a linked Mac that local items cannot share, with no sign-in link", () => {
    setServerMessages(buildActiveCatalog("en"), "en");
    const html = renderToStaticMarkup(<LocalShareNotice kind="chat" link="linked" />);
    assert.match(html, /Local items cannot be shared/);
    assert.match(html, /use an item in Web mode/);
    assert.doesNotMatch(html, /Sign in/);
    assert.doesNotMatch(html, /<a\s/);
  });

  void it("gives an artifact no Web mode advice, because Web mode has no artifacts", () => {
    setServerMessages(buildActiveCatalog("en"), "en");
    const html = renderToStaticMarkup(<LocalShareNotice kind="artifact" link="linked" />);
    assert.match(html, /other people cannot open a link to it\./);
    assert.doesNotMatch(html, /Web mode/);
  });

  void it("shows a spinner while the link loads, so a linked Mac never sees sign-in flash", () => {
    setServerMessages(buildActiveCatalog("en"), "en");
    assert.equal(linkState(undefined, false), "loading");
    const html = renderToStaticMarkup(<LocalShareNotice kind="chat" link="loading" />);
    assert.match(html, /role="status"/);
    assert.doesNotMatch(html, /Sign in|cannot be shared/);
  });

  void it("does not claim the user is signed out when the link load fails", () => {
    setServerMessages(buildActiveCatalog("en"), "en");
    assert.equal(linkState(undefined, true), "failed");
    const html = renderToStaticMarkup(<LocalShareNotice kind="chat" link="failed" />);
    assert.match(html, /Local items cannot be shared/);
    assert.doesNotMatch(html, /Sign in/);
    assert.doesNotMatch(html, /<a\s/);
  });

  void it("keeps a known account over a later failed reload", () => {
    const linked = { linked: true, name: null, email: "a@b.c", offline: false } as const;
    assert.equal(linkState(linked, true), "linked");
    assert.equal(linkState({ linked: false }, true), "unlinked");
    assert.equal(linkState({ linked: false }, false), "unlinked");
  });

  void it("has the Hebrew copy", () => {
    setServerMessages(buildActiveCatalog("he"), "he");
    const html = renderToStaticMarkup(<LocalShareNotice kind="chat" link="unlinked" />);
    assert.match(html, /התחבר\/י לחשבון בענן כדי לשתף/);
    assert.match(html, /התחברות באתר/);
  });

  void it("offers no sign-in link when the hosted app URL is a loopback origin", () => {
    setServerMessages(buildActiveCatalog("en"), "en");
    process.env.NEXT_PUBLIC_HOSTED_APP_URL = "http://127.0.0.1:53001";
    try {
      const html = renderToStaticMarkup(<LocalShareNotice kind="chat" link="unlinked" />);
      assert.match(html, /Sign in to a hosted account to share/);
      assert.doesNotMatch(html, /<a\s|127\.0\.0\.1/);
    } finally {
      delete process.env.NEXT_PUBLIC_HOSTED_APP_URL;
    }
  });
});

void describe("LocalVisibilityStatus", () => {
  void it("shows a loading state while the visibility setting loads", () => {
    setServerMessages(buildActiveCatalog("en"), "en");
    const html = renderToStaticMarkup(<LocalVisibilityStatus failed={false} onRetry={() => {}} />);
    assert.match(html, /role="status"/);
    assert.match(html, /Loading…/);
    assert.match(html, /<div aria-hidden="true">.*react-loading-skeleton/);
    assert.match(html, new RegExp(msg("share.visibility.label")), "the bones of the real row");
    assert.doesNotMatch(html, /<button/);
  });

  void it("shows the error and a retry button when the load fails", () => {
    setServerMessages(buildActiveCatalog("en"), "en");
    const html = renderToStaticMarkup(<LocalVisibilityStatus failed onRetry={() => {}} />);
    assert.match(html, /Could not load the public visibility setting/);
    assert.match(html, /<button[^>]*>.*Try again.*<\/button>/s);
    assert.doesNotMatch(html, /Loading…/);
  });

  void it("calls onRetry from the retry button", () => {
    setServerMessages(buildActiveCatalog("en"), "en");
    let retried = 0;
    const el = LocalVisibilityStatus({ failed: true, onRetry: () => (retried += 1) });
    const findButton = (node: unknown): { props: { onClick: () => void } } | null => {
      if (!node || typeof node !== "object") return null;
      const n = node as { props?: { onClick?: unknown; children?: unknown } };
      if (typeof n.props?.onClick === "function") return n as { props: { onClick: () => void } };
      const kids = n.props?.children;
      for (const k of Array.isArray(kids) ? kids : [kids]) {
        const hit = findButton(k);
        if (hit) return hit;
      }
      return null;
    };
    findButton(el)?.props.onClick();
    assert.equal(retried, 1);
  });

  void it("has the Hebrew error copy", () => {
    setServerMessages(buildActiveCatalog("he"), "he");
    const html = renderToStaticMarkup(<LocalVisibilityStatus failed onRetry={() => {}} />);
    assert.match(html, /נסו שוב/);
    assert.match(html, /לא ניתן לטעון את הגדרת החשיפה הציבורית/);
  });
});

type FakeWindow = { location: { origin: string }; __APP_ENV__?: Record<string, unknown> };

function setWindow(origin: string, env: Record<string, unknown>): void {
  (globalThis as { window?: FakeWindow }).window = { location: { origin }, __APP_ENV__: env };
}

const LOOPBACK = /\/\/(127\.0\.0\.1|localhost|\[::1\])(:\d+)?\//;

void describe("shareLinkUrl", () => {
  afterEach(() => {
    delete (globalThis as { window?: FakeWindow }).window;
  });

  void it("builds the hosted link from the page origin", () => {
    setWindow("https://app.example.com", { apiUrl: "https://api.example.com", appVersion: "1" });
    assert.equal(shareLinkUrl("/share/tok"), "https://app.example.com/share/tok");
  });

  void it("never returns a loopback link in the Mac app", () => {
    setWindow("http://127.0.0.1:51234", {
      apiUrl: "http://127.0.0.1:51235",
      appVersion: "1",
      localMode: true,
    });
    for (const p of ["/share/t", "/datasets/share/t"]) {
      const url = shareLinkUrl(p);
      assert.equal(url, null);
      assert.doesNotMatch(String(url), LOOPBACK);
    }
  });

  void it("returns no link while rendering on the server", () => {
    assert.equal(shareLinkUrl("/share/t"), null);
  });
});

void describe("hostedSignInUrl", () => {
  afterEach(() => {
    delete process.env.NEXT_PUBLIC_HOSTED_APP_URL;
    delete process.env.NEXT_PUBLIC_SITE_URL;
  });

  void it("points at the hosted sign-in page", () => {
    assert.equal(hostedSignInUrl(), "https://skynetml.com/login");
    process.env.NEXT_PUBLIC_HOSTED_APP_URL = "https://app.example.com";
    assert.equal(hostedSignInUrl(), "https://app.example.com/login");
  });

  void it("uses the hosted app when the configured URL is empty", () => {
    process.env.NEXT_PUBLIC_HOSTED_APP_URL = "";
    assert.equal(hostedSignInUrl(), "https://skynetml.com/login");
  });

  void it("does not use the site URL of this deployment", () => {
    process.env.NEXT_PUBLIC_SITE_URL = "https://site.example.com";
    assert.equal(hostedSignInUrl(), "https://skynetml.com/login");
  });

  void it("never returns a loopback URL", () => {
    for (const site of ["http://127.0.0.1:53001", "http://localhost:3000", "http://[::1]:3000"]) {
      process.env.NEXT_PUBLIC_HOSTED_APP_URL = site;
      assert.equal(hostedSignInUrl(), null);
    }
  });
});
