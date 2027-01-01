/*
 * node --test cannot load .tsx, so shell-nav-controls.render.test.ts runs this
 * through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { announceSidebarState } = await import("@/shared/lib/sidebar-toggle");
const { ShellNavControls } = await import("./shell-nav-controls");
const { useRouter } = await import("next/navigation");
const { setKeyRules } = await import("@/shared/lib/key-rules");
const { NAV_BUTTON_PX, NAV_GAP_PX, TOGGLE_PX } = await import("./shell-nav-layout");

after(() => dom.window.close());

async function mount(): Promise<{ container: HTMLElement; unmount: () => void }> {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      <TooltipProvider>
        <ShellNavControls dir="ltr" sidebarId="sidebar" />
      </TooltipProvider>,
    );
  });
  return {
    container,
    unmount: () => {
      React.act(() => root.unmount());
      container.remove();
    },
  };
}

function toggle(container: HTMLElement): HTMLButtonElement {
  const button = container.querySelector<HTMLButtonElement>("button[aria-controls='sidebar']");
  assert.ok(button);
  return button;
}

function navButton(container: HTMLElement, label: string): HTMLButtonElement {
  const button = container.querySelector<HTMLButtonElement>(`button[aria-label='${label}']`);
  assert.ok(button, label);
  return button;
}

void test("a fresh copy starts from the stored sidebar state", async () => {
  announceSidebarState(true);
  const collapsed = await mount();
  try {
    assert.equal(toggle(collapsed.container).getAttribute("aria-label"), "Show sidebar");
    assert.equal(toggle(collapsed.container).getAttribute("aria-expanded"), "false");
  } finally {
    collapsed.unmount();
  }

  announceSidebarState(false);
  const open = await mount();
  try {
    assert.equal(toggle(open.container).getAttribute("aria-label"), "Hide sidebar");
    assert.equal(toggle(open.container).getAttribute("aria-expanded"), "true");
  } finally {
    open.unmount();
  }
});

void test("the label follows a later sidebar state event", async () => {
  announceSidebarState(false);
  const view = await mount();
  try {
    await React.act(async () => announceSidebarState(true));
    assert.equal(toggle(view.container).getAttribute("aria-label"), "Show sidebar");
  } finally {
    view.unmount();
  }
});

void test("Back is disabled when the history cannot go back", async () => {
  const navigation = Object.assign(new dom.window.EventTarget(), {
    canGoBack: false,
    canGoForward: true,
  });
  (dom.window as unknown as { navigation?: unknown }).navigation = navigation;
  const view = await mount();
  try {
    assert.equal(navButton(view.container, "Back").disabled, true);
    assert.equal(navButton(view.container, "Forward").disabled, false);
  } finally {
    view.unmount();
    delete (dom.window as unknown as { navigation?: unknown }).navigation;
  }
});

void test("the user's keys go back and forward, only where the history can", async () => {
  const navigation = Object.assign(new dom.window.EventTarget(), {
    canGoBack: true,
    canGoForward: false,
  });
  (dom.window as unknown as { navigation?: unknown }).navigation = navigation;
  const view = await mount();
  const press = async (key: string, code: string) => {
    const event = new dom.window.KeyboardEvent("keydown", {
      key,
      code,
      altKey: true,
      bubbles: true,
      cancelable: true,
    });
    await React.act(async () => void document.body.dispatchEvent(event));
    return event.defaultPrevented;
  };
  const router = useRouter();
  const { back } = router;
  const went: string[] = [];
  router.back = () => void went.push("back");
  try {
    assert.equal(await press("[", "BracketLeft"), false, "no rule, no key");
    setKeyRules([
      { command: "navigation.back", key: "alt+[" },
      { command: "navigation.forward", key: "alt+]" },
    ]);
    assert.equal(await press("[", "BracketLeft"), true);
    assert.equal(await press("]", "BracketRight"), false, "nothing is forward");
    assert.deepEqual(went, ["back"]);
    const dialog = document.body.appendChild(document.createElement("div"));
    dialog.setAttribute("role", "dialog");
    dialog.dataset.state = "open";
    assert.equal(await press("[", "BracketLeft"), false, "a dialog keeps the page");
    dialog.remove();
    assert.deepEqual(went, ["back"]);
  } finally {
    router.back = back;
    setKeyRules(null);
    view.unmount();
    delete (dom.window as unknown as { navigation?: unknown }).navigation;
  }
});

void test("Back follows a later history change, and unmount removes the listener", async () => {
  const navigation = Object.assign(new dom.window.EventTarget(), {
    canGoBack: false,
    canGoForward: false,
  });
  const listeners = new Set<unknown>();
  const add = navigation.addEventListener.bind(navigation);
  const remove = navigation.removeEventListener.bind(navigation);
  navigation.addEventListener = (type, listener, options) => {
    listeners.add(listener);
    add(type, listener, options);
  };
  navigation.removeEventListener = (type, listener, options) => {
    listeners.delete(listener);
    remove(type, listener, options);
  };
  (dom.window as unknown as { navigation?: unknown }).navigation = navigation;
  const view = await mount();
  try {
    assert.equal(navButton(view.container, "Back").disabled, true);
    navigation.canGoBack = true;
    await React.act(async () => {
      navigation.dispatchEvent(new dom.window.Event("currententrychange"));
      await Promise.resolve();
    });
    assert.equal(navButton(view.container, "Back").disabled, false);
    assert.equal(navButton(view.container, "Forward").disabled, true);

    view.unmount();
    assert.equal(listeners.size, 0, "unmount removes the history listener");
  } finally {
    delete (dom.window as unknown as { navigation?: unknown }).navigation;
  }
});

/**
 * Return the px of one Tailwind spacing class (`<prefix>-N`, 4px a step) on an element.
 *
 * Args:
 *   el: The element.
 *   prefix: The utility name, for example "size" or "gap".
 *
 * Returns:
 *   The px value.
 */
function spacingPx(el: Element, prefix: string): number {
  const steps = el.className
    .split(/\s+/)
    .map((name) => new RegExp(`^${prefix}-(\\d+(?:\\.\\d+)?)$`).exec(name)?.[1])
    .filter((n) => n !== undefined);
  assert.equal(steps.length, 1, `${prefix}-N in "${el.className}"`);
  return Number(steps[0]) * 4;
}

void test("the rendered sizes match the layout math", async () => {
  const view = await mount();
  try {
    assert.equal(spacingPx(toggle(view.container), "size"), TOGGLE_PX);
    const back = navButton(view.container, "Back");
    assert.equal(spacingPx(back, "size"), NAV_BUTTON_PX);
    assert.equal(spacingPx(navButton(view.container, "Forward"), "size"), NAV_BUTTON_PX);
    const group = back.closest(".app-shell-nav-gap");
    assert.ok(group, "the nav group carries the glide class");
    assert.equal(spacingPx(group, "gap"), NAV_GAP_PX);
  } finally {
    view.unmount();
  }
});
