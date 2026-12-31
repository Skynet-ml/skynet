/**
 * The pre-paint half of `device-prefs.ts`. It has no React import, so the server
 * component that renders the page can use it.
 */

export const DEVICE_PREFS_KEY = "app.prefs.device";
export const DEVICE_PREFS_COOKIE = "app_device_prefs";
export const MOTION_EVENT = "skynet:reduce-motion";
export const CHAT_SIZE_MIN = 12;
export const CHAT_SIZE_MAX = 20;
/** The text size of the interface that 1rem stands for, and the limits of the user's own sizes. */
export const UI_SIZE = 16;
export const UI_SIZE_MIN = 12;
export const UI_SIZE_MAX = 22;
export const PROMPT_SIZE = 14;
export const PROMPT_SIZE_MIN = 10;
export const PROMPT_SIZE_MAX = 24;
/** A font family name: it goes into CSS between quotes. */
export const OWN_FONT = /^[\p{L}\p{N}][\p{L}\p{N} ._+&-]{0,79}$/u;
export const CONTRAST_MIN = 50;
export const CONTRAST_MAX = 200;
/** The `--chat-width` of each choice; none keeps the 48rem column. "full" is wider than any screen. */
export const CHAT_WIDTHS = { comfortable: "", wide: "72rem", full: "9999rem" };
/** The `--preview-width` of each choice; none keeps the width of the messages. */
export const PREVIEW_WIDTHS = { chat: "", wide: "72rem", full: "9999rem" };
/** How long a panel takes to open or close, in ms, and the longest choice. */
export const PANEL_MOTION = 340;
export const PANEL_MOTION_MAX = 400;

/**
 * Inline `<head>` script: applies the user's fonts and text sizes, the chat width, the contrast and reduced motion before the first
 * paint. It also makes each `prefers-reduced-motion` query follow the user's choice, because
 * components and the motion library ask `matchMedia` and never see the attribute.
 */
export const DEVICE_PREFS_INIT_SCRIPT = `(function(){var r=document.documentElement;try{var s=null;try{var m=document.cookie.match(/(?:^|; )${DEVICE_PREFS_COOKIE}=([^;]*)/);if(m)s=decodeURIComponent(m[1])}catch(e){}if(s===null)s=localStorage.getItem(${JSON.stringify(
  DEVICE_PREFS_KEY,
)});var p=JSON.parse(s||"{}")||{};if(p.reduceMotion==="on")r.setAttribute("data-reduce-motion","");var u=p.uiSize;u=typeof u==="number"&&u>=${UI_SIZE_MIN}&&u<=${UI_SIZE_MAX}?u:${UI_SIZE};if(u!==${UI_SIZE})r.style.fontSize=u+"px";if(typeof p.chatSize==="number"&&p.chatSize>=${CHAT_SIZE_MIN}&&p.chatSize<=${CHAT_SIZE_MAX})r.style.setProperty("--chat-font-size",p.chatSize/u+"rem");var o=function(f,a){if(typeof f==="string"&&${String(OWN_FONT)}.test(f)){r.setAttribute("data-own-"+a,"");r.style.setProperty("--own-"+a,JSON.stringify(f))}};o(p.uiFont,"ui-font");o(p.promptFont,"prompt-font");var z=p.promptSize;if(typeof z==="number"&&z!==${PROMPT_SIZE}&&z>=${PROMPT_SIZE_MIN}&&z<=${PROMPT_SIZE_MAX}){r.setAttribute("data-own-prompt-size","");r.style.setProperty("--own-prompt-size",z+"px")}var w=${JSON.stringify(CHAT_WIDTHS)}[p.chatWidth];if(typeof w==="string"&&w)r.style.setProperty("--chat-width",w);var h=${JSON.stringify(PREVIEW_WIDTHS)}[p.htmlPreviewWidth];if(typeof h==="string"&&h)r.style.setProperty("--preview-width",h);var d=p.panelMotion;if(typeof d==="number"&&d!==${PANEL_MOTION}&&d>=0&&d<=${PANEL_MOTION_MAX})r.style.setProperty("--panel-motion",d+"ms");if(p.fontSmoothing===false)r.setAttribute("data-system-smoothing","");var c=p.contrast;if(typeof c==="number"&&c!==100&&c>=${CONTRAST_MIN}&&c<=${CONTRAST_MAX}){r.setAttribute("data-contrast","");r.style.setProperty("--contrast",c)}}catch(e){}try{var real=window.matchMedia.bind(window);window.matchMedia=function(q){var l=real(q);if(!/^\\(prefers-reduced-motion(: reduce)?\\)$/.test(q))return l;var t=new EventTarget(),last;var on=function(){return l.matches||r.hasAttribute("data-reduce-motion")};last=on();var tell=function(){var n=on();if(n===last)return;last=n;var e=new Event("change");e.matches=n;e.media=l.media;t.dispatchEvent(e);if(t.onchange)t.onchange(e)};var count=0;var add=t.addEventListener.bind(t),remove=t.removeEventListener.bind(t);t.addEventListener=function(k,f,o){if(!count++){last=on();l.addEventListener("change",tell);window.addEventListener("${MOTION_EVENT}",tell)}add(k,f,o)};t.removeEventListener=function(k,f,o){remove(k,f,o);if(count&&!--count){l.removeEventListener("change",tell);window.removeEventListener("${MOTION_EVENT}",tell)}};t.addListener=function(f){t.addEventListener("change",f)};t.removeListener=function(f){t.removeEventListener("change",f)};t.media=l.media;t.onchange=null;Object.defineProperty(t,"matches",{get:on});return t}}catch(e){}})();`;
