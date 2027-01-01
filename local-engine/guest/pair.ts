/** The page of a pair link. It gives the code of the link to Skynet's web screens in this browser, or to the T3 Code app on a phone. */
import { el, notice } from "./dom.ts";
import { buildPairingAppLink, getPairingTokenFromUrl, setPairingTokenOnUrl } from "./t3.ts";
import { pageTexts } from "./texts.ts";
import { webOriginOf } from "../src/web-port.ts";

const texts = pageTexts(document, navigator.languages);
document.title = texts("guest_page.pair.title");
addEventListener("hashchange", () => location.reload());

const code = getPairingTokenFromUrl(new URL(location.href));
if (code) {
  const screens = webOriginOf(new URL(location.href));
  const copied = el("p", { role: "status" });
  const copy = async () => {
    copied.textContent = await navigator.clipboard.writeText(location.href).then(() => texts("guest_page.pair.copied"), () => texts("guest_page.pair.copy_failed"));
  };
  const app = el("a", { className: "button", href: buildPairingAppLink(location.href) }, texts("guest_page.pair.open"));
  const body = el("p", {}, texts("guest_page.pair.body"));
  document.body.replaceChildren(notice(texts("guest_page.pair.title"), undefined, body, app,
    el("button", { type: "button", className: "quiet", onclick: () => void copy() }, texts("guest_page.pair.copy")), copied));
  // The screens have their own port. A forwarded port or a firewall can leave it out, and then only the app is left.
  fetch(`${screens}/skynet.png`, { mode: "no-cors", signal: AbortSignal.timeout(5000) }).then(() => {
    body.textContent = texts("guest_page.pair.body_browser");
    app.className = "button quiet";
    app.before(el("a", { className: "button", href: setPairingTokenOnUrl(new URL("/pair", screens), code).href }, texts("guest_page.pair.browser")));
  }, () => {
    body.after(el("p", {}, texts("guest_page.pair.no_browser", { port: new URL(screens).port })));
  });
} else {
  document.body.replaceChildren(notice(texts("guest_page.pair.invalid"), texts("guest_page.pair.invalid_body")));
}
