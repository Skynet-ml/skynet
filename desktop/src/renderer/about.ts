/** Fill the About window from the query string that the main process sets. */

import en from "./locales/en.json";
import { mountWordmark } from "./wordmark";

const params = new URLSearchParams(location.search);

function setText(id: string, text: string): void {
  (document.getElementById(id) as HTMLElement).textContent = text;
}

for (const node of document.querySelectorAll<HTMLElement>("[data-i18n]")) {
  node.textContent = en[node.dataset.i18n as keyof typeof en];
}

mountWordmark(document.getElementById("wordmark") as HTMLElement);

const version = en["about.version"].replace("{version}", params.get("version") ?? "");
const commit = params.get("commit");
setText("version", commit ? `${version} (${commit})` : version);

const builtAt = Number(params.get("builtAt"));
if (builtAt > 0) {
  setText("built", new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(builtAt));
}
