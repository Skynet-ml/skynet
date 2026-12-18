/*
 * Renders docs Markdown links on the server, as the docs page does.
 * docs-markdown.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { DOCS_CHROME } from "../lib/chrome";
import { DocsMarkdown } from "./docs-markdown";

Object.assign(globalThis, { React });

const html = () =>
  renderToStaticMarkup(<DocsMarkdown source="[See all platforms](/download)" locale="en" chrome={DOCS_CHROME.en} />);

afterEach(() => {
  delete process.env.APP_LOCAL_MODE;
  delete process.env.APP_HOSTED_APP_URL;
});

void test("the hosted docs keep the in-app Downloads link", () => {
  assert.match(html(), /href="\/download"/);
});

void test("the Mac app links the Downloads page on the hosted app (SKY-1304)", () => {
  process.env.APP_LOCAL_MODE = "1";
  process.env.APP_HOSTED_APP_URL = "https://staging.skynetml.com";
  const out = html();
  assert.match(out, /href="https:\/\/staging\.skynetml\.com\/download"/);
  assert.match(out, /target="_blank"/);
});
