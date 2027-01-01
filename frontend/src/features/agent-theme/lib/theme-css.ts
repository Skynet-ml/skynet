/**
 * The style sheet of a theme that an agent wrote. It is untrusted: a `url()` on an attribute selector can send what is on the
 * screen to another host. So the browser parses it first, and only declarations that load nothing stay.
 */

/** The names that T3 tells an agent to style, and the same thing on Skynet's page. */
const HOOKS: ReadonlyArray<readonly [RegExp, string]> = [
  [/\[data-slot=["']?sidebar(?:-inner)?["']?\]/g, ".app-sidebar-rail"],
  [/\[data-workspace-area=["']?conversation["']?\]/g, "[data-agent-chat]"],
  [/\.messages-timeline-scroll\b/g, "[data-agent-thread]"],
  [/\[data-timeline-row-kind(?:=[^\]]*)?\]/g, "[data-user-message]"],
  [/\[data-message-role=["']?user["']?\]/g, ":has(>div>[data-user-message-bubble])"],
  [/\[data-message-role=["']?assistant["']?\]/g, "[data-agent-reply]"],
  [/\.chat-markdown-codeblock\b/g, ".md-code"],
  [/\.chat-markdown\b(?!-)/g, ".md-root:not(.md-user)"],
  [/\.composer-tiptap\b/g, "[data-chat-composer-form] :is(textarea,[contenteditable])"],
  [/\[data-thread-details-card\]/g, "[data-chat-details]"],
  [/\[data-slot=["']?switch["']?\]/g, '[role="switch"]'],
  [/\[data-slot=["']?dialog-popup["']?\]/g, '[data-slot="dialog-content"]'],
  [/\[data-slot=["']?popover-popup["']?\]/g, '[data-slot="popover-content"]'],
  [/\[data-slot=["']?tooltip-popup["']?\]/g, '[data-slot="tooltip-content"]'],
  [
    /\[data-slot=["']?menu-popup["']?\]/g,
    ':is([data-slot="dropdown-menu-content"],[data-slot="context-menu-content"])',
  ],
];

const forSkynet = (css: string) =>
  HOOKS.reduce((text, [name, own]) => text.replace(name, own), css);

// Read left to right, as CSS does, so a quote or a comment inside an address hides nothing.
const HARMLESS =
  /\/\*[\s\S]*?\*\/|url\([ \t\n\f\r]*(?:"(?:data:|#)[^"\\\n]*"|'(?:data:|#)[^'\\\n]*'|(?:data:|#)[^)"'\\]*)[ \t\n\f\r]*\)|"(?:\\[\s\S]|[^"\\\n])*"|'(?:\\[\s\S]|[^'\\\n])*'/gi;

/** True when a value can load a file. An escape outside a string can spell `url`, so it counts too. */
export function loadsFile(value: string): boolean {
  const code = value.replace(HARMLESS, (token) => (token.startsWith("/*") ? " " : ""));
  return /url\(|image(?:-set)?\(|src\(|\\/i.test(code);
}

function cleanStyle(style: CSSStyleDeclaration): void {
  const names = Array.from({ length: style.length }, (_, at) => style.item(at));
  for (const name of names) {
    if (loadsFile(style.getPropertyValue(name))) style.removeProperty(name);
  }
  // A shorthand with var() reads "" by its parts; only the whole text shows what it holds.
  const pending = names.filter(
    (name) => !name.startsWith("--") && style.getPropertyValue(name) === "",
  );
  if (pending.length && loadsFile(style.cssText)) {
    for (const name of pending) style.removeProperty(name);
  }
}

type Rules = Pick<CSSStyleSheet, "cssRules" | "deleteRule">;

/** Keeps only the kinds of rule that it can check, so a new kind that loads a file goes by default. */
export function cleanRules(parent: Rules): void {
  for (let at = parent.cssRules.length - 1; at >= 0; at--) {
    const rule = parent.cssRules[at]!;
    const styled = "style" in rule;
    if (styled) cleanStyle(rule.style as CSSStyleDeclaration);
    if (rule.type === CSSRule.KEYFRAMES_RULE) {
      for (const frame of Array.from((rule as CSSKeyframesRule).cssRules)) {
        cleanStyle((frame as CSSKeyframeRule).style);
      }
    } else if ("cssRules" in rule && "deleteRule" in rule) {
      cleanRules(rule as CSSRule & Rules);
    } else if ("initialValue" in rule) {
      if (loadsFile(String(rule.initialValue ?? ""))) parent.deleteRule(at);
      // The names of layers and namespaces load nothing.
    } else if (!styled && !("nameList" in rule) && rule.type !== CSSRule.NAMESPACE_RULE) {
      parent.deleteRule(at);
    }
  }
}

let sheet: CSSStyleSheet | null = null;
let shown = "";

/** Shows the style sheet of a theme in place of the one before. Empty: none. */
export function showThemeCss(css: string): void {
  if (css === shown) return;
  if (!sheet) {
    // An adopted sheet comes after the page's own ones and cannot hold @import.
    sheet = new CSSStyleSheet();
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  }
  try {
    sheet.replaceSync(forSkynet(css));
    cleanRules(sheet);
    shown = css;
  } catch {
    // A sheet that is half clean can still load a file.
    sheet.replaceSync("");
    shown = "";
  }
}
