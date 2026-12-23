// The script that the agent browser runs inside each page, in an isolated
// world: the page's own scripts cannot see or change it. It gives each element
// that it reports a stable `ref_N` id, so a later click or fill finds the same
// element. The ids live in this world's globals, so a new document starts over.

/** The world id for the agent's page script; the page's own scripts run in world 0. */
export const PAGE_WORLD_ID = 4711;

// Plain JavaScript (no TypeScript) because Chromium runs the string as it is.
export const PAGE_SCRIPT = String.raw`(() => {
  if (globalThis.__skynetPage) return;
  const refs = new Map();
  const ids = new WeakMap();
  let counter = 0;
  const INTERACTIVE_ROLES = new Set(["button", "link", "textbox", "searchbox", "checkbox", "radio", "combobox", "listbox",
    "option", "menuitem", "menuitemcheckbox", "menuitemradio", "tab", "switch", "slider", "spinbutton", "treeitem"]);
  const LANDMARKS = { nav: "navigation", main: "main", header: "banner", footer: "contentinfo", aside: "complementary",
    form: "form", table: "table", ul: "list", ol: "list", li: "listitem", img: "img", dialog: "dialog",
    h1: "heading", h2: "heading", h3: "heading", h4: "heading", h5: "heading", h6: "heading", p: "paragraph",
    tr: "row", td: "cell", th: "columnheader", label: "label", option: "option", summary: "button", section: "region" };

  const ROLES = new Set([...INTERACTIVE_ROLES, ...Object.values(LANDMARKS), "alert", "alertdialog", "application", "article",
    "blockquote", "caption", "cell", "code", "definition", "deletion", "directory", "document", "emphasis", "feed", "figure",
    "generic", "grid", "gridcell", "group", "image", "insertion", "log", "marquee", "math", "menu", "menubar", "meter", "none",
    "note", "presentation", "progressbar", "radiogroup", "rowgroup", "rowheader", "scrollbar", "search", "separator", "status",
    "strong", "subscript", "superscript", "tablist", "tabpanel", "term", "time", "timer", "toolbar", "tooltip", "tree", "treegrid"]);
  // Words in a field's attributes or label that mean a password, a one-time code or a card number.
  const SECRET = /pass-?(word|wd|code|phrase)|-(pwd|pin|otp|csc|2fa|tfa|mfa)-|totp|one-?time|(verification|security|auth|authentication|sms|login)-?code|card-?(number|num|no-|exp|holder)|name-on-card|-cc-?(name|given|additional|family|num|exp|csc|type)|-(expiry|expiration|exp-(date|month|year)|mm-yy(yy)?)-|cvv|cvc|סי?סמ[האת]|קוד-(ה?אימות|ה?אבטחה|ה?חד-?פעמי|סודי)/;

  function refOf(el) {
    let id = ids.get(el);
    if (!id) {
      counter += 1;
      id = "ref_" + counter;
      ids.set(el, id);
      refs.set(id, new WeakRef(el));
    }
    return id;
  }

  function byRef(id) {
    const el = refs.get(id)?.deref();
    return el && el.isConnected ? el : null;
  }

  function roleOf(el) {
    // The page writes this attribute, so only a real role name may go into the tree.
    const explicit = (el.getAttribute("role") || "").toLowerCase().split(/\s+/).find((name) => ROLES.has(name));
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === "a") return el.hasAttribute("href") ? "link" : null;
    if (tag === "button") return "button";
    if (tag === "select") return el.multiple ? "listbox" : "combobox";
    if (tag === "textarea") return "textbox";
    if (tag === "input") {
      const type = (el.getAttribute("type") || "text").toLowerCase();
      if (type === "hidden") return null;
      if (type === "checkbox" || type === "radio") return type;
      if (["button", "submit", "reset", "image"].includes(type)) return "button";
      if (type === "range") return "slider";
      if (type === "number") return "spinbutton";
      if (type === "search") return "searchbox";
      return "textbox";
    }
    if (editable(el)) return "textbox";
    return LANDMARKS[tag] || null;
  }

  function editable(el) {
    return el.isContentEditable && el.hasAttribute("contenteditable");
  }

  function hidden(el) {
    if (el.getAttribute("aria-hidden") === "true" || el.hidden) return true;
    const style = getComputedStyle(el);
    return style.display === "none" || style.visibility === "hidden";
  }

  function clip(text, max) {
    const flat = (text || "").replace(/\s+/g, " ").trim();
    return flat.length > max ? flat.slice(0, max - 1) + "…" : flat;
  }

  function secretText(el) {
    return (editable(el) || el.localName === "textarea") && secret(el);
  }

  // The text of an element, without the value of a secret field in it. With
  // "visible" it is the text that the page shows, else all the text.
  function textOf(el, visible) {
    if (secretText(el)) return el.textContent.trim() ? "(value hidden)" : "";
    if (![...el.querySelectorAll("[contenteditable], textarea")].some(secretText)) return (visible ? el.innerText : el.textContent) || "";
    let text = "";
    for (const node of el.childNodes) {
      if (node.nodeType === 3) text += node.textContent.replace(/\s+/g, " ");
      if (node.nodeType !== 1 || (visible && hidden(node))) continue;
      const inline = node.localName !== "br" && /^(inline|contents)/.test(getComputedStyle(node).display);
      text += inline ? textOf(node, visible) : "\n" + textOf(node, visible) + "\n";
    }
    return text.replace(/\n\s*\n/g, "\n\n");
  }

  function nameOf(el, role, read = textOf) {
    const label = el.getAttribute("aria-label");
    if (label) return clip(label, 100);
    const by = el.getAttribute("aria-labelledby");
    if (by) {
      const text = by.split(/\s+/).map((id) => document.getElementById(id)).map((target) => (target ? read(target) : "")).join(" ");
      if (text.trim()) return clip(text, 100);
    }
    // The text of an editor is its value, which can be secret, so it is never the name.
    if (editable(el)) return clip(el.getAttribute("title") || "", 100);
    const tag = el.tagName.toLowerCase();
    if (tag === "img") return clip(el.getAttribute("alt") || "", 100);
    if (tag === "input" || tag === "textarea" || tag === "select") {
      if (el.labels && el.labels.length) return clip(read(el.labels[0]), 100);
      const type = (el.getAttribute("type") || "").toLowerCase();
      if (["button", "submit", "reset"].includes(type)) return clip(el.value, 100);
      return clip(el.getAttribute("placeholder") || el.getAttribute("title") || el.getAttribute("name") || "", 100);
    }
    if (role && ["list", "table", "form", "navigation", "main", "banner", "contentinfo", "complementary", "region", "dialog", "row"].includes(role)) {
      return clip(el.getAttribute("title") || "", 100);
    }
    return clip(read(el, true) || read(el) || el.getAttribute("title") || "", 100);
  }

  function interactive(el, role) {
    if (role && INTERACTIVE_ROLES.has(role)) return true;
    const tabindex = el.getAttribute("tabindex");
    return el.hasAttribute("onclick") || (tabindex !== null && Number(tabindex) >= 0);
  }

  const passwords = new WeakSet();

  function secret(el) {
    // A "show password" button turns the field into a text field, so remember it.
    if (el.type === "password") passwords.add(el);
    if (passwords.has(el) || (el.maxLength === 1 && el.inputMode === "numeric")) return true;
    // The raw label text is only tested, never shown. textOf() here would call secret() again without an end.
    const hints = [el.getAttribute("autocomplete"), el.getAttribute("name"), el.id, el.getAttribute("placeholder"), nameOf(el, null, (label) => label.textContent)];
    return hints.some((hint) => SECRET.test("-" + (hint || "").replace(/([a-z])([A-Z])/g, "$1-$2").toLowerCase().replace(/[^a-z0-9א-ת]+/g, "-") + "-"));
  }

  function stateOf(el) {
    const parts = [];
    const tag = el.tagName.toLowerCase();
    const show = (value) => parts.push(secret(el) ? "filled (value hidden)" : "value=" + JSON.stringify(clip(value, 80)));
    if ((tag === "input" || tag === "textarea") && !["checkbox", "radio", "button", "submit", "reset"].includes((el.type || "").toLowerCase())) {
      if (el.value) show(el.value);
    }
    if (tag === "select" && el.selectedOptions && el.selectedOptions[0]) show(el.selectedOptions[0].text);
    if (editable(el) && el.innerText.trim()) show(textOf(el, true));
    if (el.checked === true) parts.push("checked");
    if (el.disabled === true) parts.push("disabled");
    if (tag === "a" && el.href) parts.push("href=" + JSON.stringify(el.getAttribute("href").slice(0, 120)));
    if (/^h[1-6]$/.test(tag)) parts.push("level=" + tag[1]);
    return parts.length ? " " + parts.join(" ") : "";
  }

  function ownText(el) {
    let text = "";
    for (const node of el.childNodes) if (node.nodeType === 3) text += node.textContent;
    return clip(text, 100);
  }

  function walk(el, depth, maxDepth, onlyInteractive, lines) {
    if (depth > maxDepth || hidden(el)) return;
    const role = roleOf(el);
    const act = interactive(el, role);
    const shown = onlyInteractive ? act : Boolean(role) || act;
    let next = depth;
    if (shown) {
      const name = nameOf(el, role);
      const line = "  ".repeat(depth) + "- " + (role || "generic") + (name ? " " + JSON.stringify(name) : "") + " [" + refOf(el) + "]" + stateOf(el);
      lines.push(line);
      next = depth + 1;
    } else if (!onlyInteractive) {
      const text = ownText(el);
      if (text) lines.push("  ".repeat(depth) + "- text " + JSON.stringify(text));
    }
    if (secretText(el)) return;
    // Leaf controls hold no useful children.
    if (shown && role && ["button", "link", "textbox", "searchbox", "combobox", "option", "img", "heading", "checkbox", "radio"].includes(role)) return;
    for (const child of el.children) walk(child, next, maxDepth, onlyInteractive, lines);
  }

  function lines(options) {
    const root = options.refId ? byRef(options.refId) : document.body;
    if (!root) return null;
    const out = [];
    walk(root, 0, options.depth, options.filter === "interactive", out);
    return out;
  }

  globalThis.__skynetPage = {
    snapshot(options) {
      const out = lines(options);
      if (out === null) return { error: "No element has the reference " + options.refId + ". Read the page again." };
      let text = out.join("\n");
      let cut = false;
      if (text.length > options.maxChars) {
        text = text.slice(0, options.maxChars);
        cut = true;
      }
      return { text, cut, viewport: { width: innerWidth, height: innerHeight }, title: document.title, url: location.href };
    },
    find(query) {
      const needle = query.toLowerCase();
      return lines({ depth: 100, filter: "all" }).filter((line) => line.includes("[ref_") && line.toLowerCase().includes(needle)).map((line) => line.trim());
    },
    text(maxChars) {
      const root = document.querySelector("article") || document.querySelector("main") || document.body;
      const text = root ? textOf(root, true) : "";
      return { text: text.length > maxChars ? text.slice(0, maxChars) : text, cut: text.length > maxChars, title: document.title, url: location.href };
    },
    point(id) {
      const el = byRef(id);
      if (!el) return { error: "No element has the reference " + id + ". Read the page again." };
      el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
      const box = el.getBoundingClientRect();
      if (box.width === 0 || box.height === 0) return { error: "The element " + id + " has no size on the page." };
      return { x: box.left + box.width / 2, y: box.top + box.height / 2 };
    },
    fill(id, value) {
      const el = byRef(id);
      if (!el) return { error: "No element has the reference " + id + ". Read the page again." };
      el.scrollIntoView({ block: "center", behavior: "instant" });
      const tag = el.tagName.toLowerCase();
      if (tag === "select") {
        const want = String(value);
        const option = [...el.options].find((o) => o.value === want) || [...el.options].find((o) => o.text.trim() === want.trim());
        if (!option) return { error: "The list " + id + " has no option " + JSON.stringify(want) + "." };
        el.value = option.value;
      } else if (tag === "input" && ["checkbox", "radio"].includes((el.type || "").toLowerCase())) {
        const want = value === true || value === "true";
        // Only a real click tells a page that keeps the state itself, such as a React page.
        if (el.checked !== want) el.click();
        if (el.checked !== want) return { error: "The page did not change " + id + ". It can be disabled, or a radio button that only another choice clears." };
        return { secret: false };
      } else if (tag === "input" || tag === "textarea") {
        el.focus();
        el.value = String(value);
      } else if (el.isContentEditable) {
        el.focus();
        el.textContent = String(value);
      } else {
        return { error: "The element " + id + " is not a form field." };
      }
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return { secret: secret(el) };
    },
    hasText(text) {
      // The check must see only what the agent may see, or it could guess a hidden value letter by letter.
      return (document.body ? textOf(document.body, true) : "").includes(text);
    },
    viewport() {
      return { width: innerWidth, height: innerHeight };
    },
  };
})();`;

/**
 * Build the script that calls one page function, after the setup script.
 *
 * Args:
 *   fn: The function name on `__skynetPage`.
 *   args: Its arguments; they go in as JSON, never as code.
 *
 * Returns:
 *   Source to run in `PAGE_WORLD_ID`.
 */
export function pageCall(fn: string, ...args: unknown[]): string {
  return `${PAGE_SCRIPT}\nglobalThis.__skynetPage[${JSON.stringify(fn)}](...${JSON.stringify(args)});`;
}
