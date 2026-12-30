/**
 * The pre-paint half of `device-prefs.ts`. It has no React import, so the server
 * component that renders the page can use it.
 */

export const DEVICE_PREFS_KEY = "app.prefs.device";
export const DEVICE_PREFS_COOKIE = "app_device_prefs";
export const MOTION_EVENT = "skynet:reduce-motion";
export const CHAT_SIZE_MIN = 12;
export const CHAT_SIZE_MAX = 20;
export const CONTRAST_MIN = 50;
export const CONTRAST_MAX = 200;
/** The `--chat-width` of each choice; none keeps the 48rem column. "full" is wider than any screen. */
export const CHAT_WIDTHS = { comfortable: "", wide: "72rem", full: "9999rem" };

/**
 * Inline `<head>` script: applies the chat text size, the chat width, the contrast and reduced motion before the first
 * paint. It also makes each `prefers-reduced-motion` query follow the user's choice, because
 * components and the motion library ask `matchMedia` and never see the attribute.
 */
export const DEVICE_PREFS_INIT_SCRIPT = `(function(){var r=document.documentElement;try{var s=null;try{var m=document.cookie.match(/(?:^|; )${DEVICE_PREFS_COOKIE}=([^;]*)/);if(m)s=decodeURIComponent(m[1])}catch(e){}if(s===null)s=localStorage.getItem(${JSON.stringify(
  DEVICE_PREFS_KEY,
)});var p=JSON.parse(s||"{}")||{};if(p.reduceMotion==="on")r.setAttribute("data-reduce-motion","");if(typeof p.chatSize==="number"&&p.chatSize>=${CHAT_SIZE_MIN}&&p.chatSize<=${CHAT_SIZE_MAX})r.style.setProperty("--chat-font-size",p.chatSize/16+"rem");var w=${JSON.stringify(CHAT_WIDTHS)}[p.chatWidth];if(typeof w==="string"&&w)r.style.setProperty("--chat-width",w);var c=p.contrast;if(typeof c==="number"&&c!==100&&c>=${CONTRAST_MIN}&&c<=${CONTRAST_MAX}){r.setAttribute("data-contrast","");r.style.setProperty("--contrast",c)}}catch(e){}try{var real=window.matchMedia.bind(window);window.matchMedia=function(q){var l=real(q);if(!/^\\(prefers-reduced-motion(: reduce)?\\)$/.test(q))return l;var t=new EventTarget(),last;var on=function(){return l.matches||r.hasAttribute("data-reduce-motion")};last=on();var tell=function(){var n=on();if(n===last)return;last=n;var e=new Event("change");e.matches=n;e.media=l.media;t.dispatchEvent(e);if(t.onchange)t.onchange(e)};var count=0;var add=t.addEventListener.bind(t),remove=t.removeEventListener.bind(t);t.addEventListener=function(k,f,o){if(!count++){last=on();l.addEventListener("change",tell);window.addEventListener("${MOTION_EVENT}",tell)}add(k,f,o)};t.removeEventListener=function(k,f,o){remove(k,f,o);if(count&&!--count){l.removeEventListener("change",tell);window.removeEventListener("${MOTION_EVENT}",tell)}};t.addListener=function(f){t.addEventListener("change",f)};t.removeListener=function(f){t.removeEventListener("change",f)};t.media=l.media;t.onchange=null;Object.defineProperty(t,"matches",{get:on});return t}}catch(e){}})();`;
