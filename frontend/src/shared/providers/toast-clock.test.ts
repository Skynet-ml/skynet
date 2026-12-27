import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { JSDOM } from "jsdom";

const css = readFileSync(new URL("../../app/globals.css", import.meta.url), "utf8");

void test("Reduce motion in the settings does not cut the clock of a toast", () => {
  const rule = [...css.matchAll(/(html\[data-reduce-motion\][^{}]*)\{([^}]*)\}/g)].find((match) =>
    /animation-duration/.test(match[2] ?? ""),
  );
  assert.ok(rule?.[1], "no rule cuts the motion");
  // jsdom matches no pseudo-elements.
  const selector = rule[1]
    .split(/,(?![^(]*\))/)
    .filter((part) => !part.includes("::"))
    .join(",");
  const { document } = new JSDOM(
    `<html data-reduce-motion><body>
      <div class="Toastify__toast toast-enter"></div>
      <div role="progressbar" class="Toastify__progress-bar Toastify__progress-bar--animated"></div>
    </body></html>`,
  ).window;
  // react-toastify closes a toast when the animation of this bar ends.
  assert.equal(document.querySelector("[role=progressbar]")?.matches(selector), false);
  assert.equal(document.querySelector(".toast-enter")?.matches(selector), true);
});
