/**
 * The sign-in page of Skynet's web screens for another device. `src/web-access.ts` sends it on its own port, also in the place
 * of a screen when the browser has no session. It trades the code of a pairing link for a session, then the screens open.
 */
import { notice } from "./dom.ts";
import { getPairingTokenFromUrl } from "./t3.ts";
import { pageTexts } from "./texts.ts";

const texts = pageTexts(document, navigator.languages);
const show = (name: "signing_in" | "refused" | "failed" | "signed_out") =>
  document.body.replaceChildren(notice(texts(`guest_page.browser.${name}`), name === "signing_in" ? undefined : texts(`guest_page.browser.${name}_body`)));
document.title = texts("guest_page.browser.title");
addEventListener("hashchange", () => location.reload());

const credential = location.pathname === "/pair" ? getPairingTokenFromUrl(new URL(location.href)) : null;
if (credential) {
  show("signing_in");
  // The code must not stay in the history of the browser.
  history.replaceState(null, "", "/pair");
  void fetch("/pair", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ credential }) })
    .then((answer) => answer.status, () => 0)
    .then((status) => (status === 200 ? location.replace("/") : show(status === 401 ? "refused" : "failed")));
} else {
  show("signed_out");
}
