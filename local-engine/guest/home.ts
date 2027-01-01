/** Each other address of the engine in a browser. There is nothing to use there. */
import { notice } from "./dom.ts";
import { pageTexts } from "./texts.ts";

const texts = pageTexts(document, navigator.languages);
document.title = texts("guest_page.home.title");
document.body.replaceChildren(notice(texts("guest_page.home.title"), texts("guest_page.home.body")));
