/** The page of a pair link. The link connects the T3 Code app on a phone, so the page gives it to that app. */
import { el, notice } from "./dom.ts";
import { buildPairingAppLink, getPairingTokenFromUrl } from "./t3.ts";
import { pageTexts } from "./texts.ts";

const texts = pageTexts(document, navigator.languages);
document.title = texts("guest_page.pair.title");
addEventListener("hashchange", () => location.reload());

if (getPairingTokenFromUrl(new URL(location.href))) {
  const copied = el("p", { role: "status" });
  const copy = async () => {
    copied.textContent = await navigator.clipboard.writeText(location.href).then(() => texts("guest_page.pair.copied"), () => texts("guest_page.pair.copy_failed"));
  };
  document.body.replaceChildren(notice(texts("guest_page.pair.title"), texts("guest_page.pair.body"),
    el("a", { className: "button", href: buildPairingAppLink(location.href) }, texts("guest_page.pair.open")),
    el("button", { type: "button", className: "quiet", onclick: () => void copy() }, texts("guest_page.pair.copy")), copied));
} else {
  document.body.replaceChildren(notice(texts("guest_page.pair.invalid"), texts("guest_page.pair.invalid_body")));
}
