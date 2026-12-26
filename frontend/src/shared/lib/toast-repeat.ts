import { createElement } from "react";
import type { Id, ToastContent, ToastOptions } from "react-toastify";

type Show = (content: ToastContent, options?: ToastOptions) => Id;
type ToastApi = Record<"success" | "info" | "error" | "warning" | "warn", Show> & {
  isActive: (id: Id) => boolean;
  update: (id: Id, options: ToastOptions & { render: ToastContent }) => void;
};

/**
 * Show one toast for one message: the same type and text again refreshes the
 * open toast instead of adding a second one.
 *
 * A repeat restarts the timer and replaces the text node, so the text pulses
 * and a screen reader announces it again. A toast that already closes does not
 * take a repeat: the message then gets a new toast, so no message is lost.
 * Calls with their own `toastId` or with an element as content stay as they are.
 *
 * Args:
 *   api: The toast functions of react-toastify. The call replaces them in place,
 *     so each caller gets the rule.
 */
export function mergeRepeatedToasts(api: ToastApi): void {
  const shown = new Map<string, Id>();
  let repeats = 0;
  for (const [name, type] of [
    ["success", "success"],
    ["info", "info"],
    ["error", "error"],
    ["warning", "warning"],
    ["warn", "warning"],
  ] as const) {
    const show = api[name];
    api[name] = (content, options) => {
      if (typeof content !== "string" || options?.toastId !== undefined) return show(content, options);
      const key = `${type}:${content}`;
      const open = shown.get(key);
      if (open !== undefined && api.isActive(open)) {
        const render = createElement("span", { key: ++repeats, className: "toast-repeat" }, content);
        // The library waits 100 ms before an update unless the delay is not a number.
        api.update(open, { ...options, delay: undefined, render });
        return open;
      }
      const id = show(content, options);
      shown.set(key, id);
      return id;
    };
  }
}
