import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { isAddress, isSearchTemplate, pageAddress, searchUrl } from "./browser-address.ts";

describe("the address bar", () => {
  it("opens an address", () => {
    for (const text of [
      "https://example.com/a b", "http://x", "example.com", "example.com/a?b=c", "//cdn.example.com",
      "localhost", "localhost:3000", "localhost:3000/a b", "app.localhost/x", "myhost:8080", "127.0.0.1",
      "192.168.1.4:3000/x", "[::1]:5173", "about:blank", "mailto:a@b.co", "admin@localhost:3000",
    ])
      assert.equal(isAddress(text), true, text);
  });

  it("searches for all other text", () => {
    for (const text of [
      "how to center a div", "react", "localhost is down", "std::vector", "re:invent", "react@19.2.0",
      "dana@example.com", "example.com is down", "what is 1.2.3.4", ".gitignore", "شمس", "מה השעה",
    ])
      assert.equal(isAddress(text), false, text);
  });

  it("escapes the words and keeps a dollar sign", () => {
    assert.equal(searchUrl("google", "", "a&b $& c"), "https://www.google.com/search?q=a%26b%20%24%26%20c");
  });

  it("uses the own engine only when the words cannot choose the site", () => {
    assert.equal(isSearchTemplate("https://docs.example.com/find?q=%s"), true);
    for (const bad of [
      "https://example.com/", "https://%s.example.com/", "https://%s@example.com/", "ftp://example.com/%s",
      "javascript:alert('%s')", "nonsense %s", "",
    ])
      assert.equal(isSearchTemplate(bad), false, bad);
    assert.equal(searchUrl("custom", "https://%s.example.com/", "x"), "https://duckduckgo.com/?q=x");
    assert.equal(searchUrl("custom", "https://e.example/%s", "x"), "https://e.example/x");
  });

  it("completes an address, with http only for this computer", () => {
    for (const [text, url] of [
      [" example.com/a ", "https://example.com/a"],
      ["//cdn.example.com", "https://cdn.example.com"],
      ["http://example.com", "http://example.com"],
      ["localhost:3000", "http://localhost:3000"],
      ["localhost/x", "http://localhost/x"],
      ["127.0.0.1", "http://127.0.0.1"],
      ["about:blank", "about:blank"],
    ])
      assert.equal(pageAddress(text!), url);
  });
});
