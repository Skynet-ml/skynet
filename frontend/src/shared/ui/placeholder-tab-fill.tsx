"use client";

import * as React from "react";

/** The example inside a placeholder: "For example: my-server" gives "my-server". */
function exampleOf(field: HTMLInputElement | HTMLTextAreaElement): string {
  const own = field.dataset.tabFill;
  // React writes a bare `data-tab-fill` as "true".
  if (own && own !== "true") return own;
  // A cut-off example ("pk-lf-…") shows a shape; it is not a value to use.
  if (field.placeholder.endsWith("…")) return "";
  return field.placeholder.replace(/^[^:：\n"]{1,24}(?::\s+|：\s*)/, "");
}

/**
 * Makes Tab turn an example placeholder into real text, as it does for the
 * suggestions in the chat. A field opts in with `data-tab-fill`; a value there
 * is used in place of the placeholder. It works once per focus, so a second Tab
 * always moves on, and Shift+Tab never fills.
 */
export function PlaceholderTabFill() {
  React.useEffect(() => {
    let filled: EventTarget | null = null;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Tab" || e.shiftKey || e.altKey || e.ctrlKey || e.metaKey) return;
      const field = e.target;
      if (!(field instanceof HTMLInputElement || field instanceof HTMLTextAreaElement)) return;
      if (field.dataset.tabFill === undefined || field.value || field === filled) return;
      if (field.readOnly || field.disabled || e.isComposing) return;
      const example = exampleOf(field);
      if (!example) return;
      e.preventDefault();
      // Stops a dialog's focus trap from moving the focus on the same key press.
      e.stopPropagation();
      filled = field;
      // Deprecated, but the only way to insert text that React sees and Undo can remove.
      document.execCommand("insertText", false, example);
    };
    const handleFocusOut = () => {
      filled = null;
    };
    document.addEventListener("keydown", handleKeyDown, true);
    document.addEventListener("focusout", handleFocusOut);
    return () => {
      document.removeEventListener("keydown", handleKeyDown, true);
      document.removeEventListener("focusout", handleFocusOut);
    };
  }, []);
  return null;
}
