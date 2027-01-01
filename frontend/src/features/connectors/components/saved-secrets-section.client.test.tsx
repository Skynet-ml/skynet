/*
 * node --test cannot load .tsx, so saved-secrets-section.render.test.ts runs this
 * file through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { SavedSecret } from "@/shared/lib/api";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/settings",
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
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

let saved: SavedSecret[] = [];
let listFails = false;
let listWait: Promise<void> | null = null;
let refusal: Record<string, unknown> | null = null;
let deleteStatus = 200;
const deletes: string[] = [];
const puts: Array<{ name: string; value: string; allowed_hosts: unknown; header?: string }> = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input), "https://api.example.test").pathname;
  const method = init?.method ?? "GET";
  const json = (body: unknown) =>
    new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  if (path === "/secrets" && method === "GET") {
    if (listWait) await listWait;
    return listFails ? new Response("{}", { status: 500 }) : json({ secrets: saved });
  }
  if (path === "/secrets" && method === "PUT") {
    const body = JSON.parse(String(init?.body));
    puts.push(body);
    if (refusal) return new Response(JSON.stringify(refusal), { status: 422 });
    return json({ id: "s-new", name: body.name, allowed_hosts: body.allowed_hosts });
  }
  if (method === "DELETE") {
    const id = path.split("/").at(-1)!;
    deletes.push(id);
    if (deleteStatus !== 200) return new Response("{}", { status: deleteStatus });
    saved = saved.filter((secret) => secret.id !== id);
    return json({});
  }
  throw new Error(`unexpected request ${method} ${path}`);
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { ToastContainer, toast } = await import("react-toastify");
const { forgetResource, prefetchResource } = await import("@/shared/hooks/use-cached-resource");
const { rememberLayout, resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { listSavedSecrets } = await import("@/shared/lib/api");
const { cancelHeldDeletes } = await import("@/shared/ui/undo-delete");
const { prefetchSavedSecrets, SavedSecretsSection } = await import("./SavedSecretsSection");

after(() => dom.window.close());

/** Type into a React input the way a user does. */
function type(input: HTMLInputElement, text: string) {
  const setter = Object.getOwnPropertyDescriptor(
    dom.window.HTMLInputElement.prototype,
    "value",
  )!.set!;
  setter.call(input, text);
  input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
}

/** Leave a field with a press somewhere else, and end the press. */
const leave = (input: HTMLInputElement) =>
  React.act(async () => {
    input.dispatchEvent(new dom.window.FocusEvent("focusout", { bubbles: true }));
    dom.window.dispatchEvent(new dom.window.MouseEvent("mouseup"));
    await new Promise((resolve) => setTimeout(resolve, 5));
  });

/** Find a button by its text or aria-label. */
function button(container: HTMLElement, label: string) {
  const found = [...container.querySelectorAll("button")].find(
    (el) => el.textContent === label || el.getAttribute("aria-label") === label,
  );
  assert.ok(found, `no button "${label}"`);
  return found;
}

/** Mount the section, open the form with "Add secret", and give the parts back. */
async function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<SavedSecretsSection />));
  assert.equal(container.querySelector("form"), null);
  await React.act(async () => button(container, "Add secret").click());
  const field = (id: string) => container.querySelector<HTMLInputElement>(`#${id}`)!;
  const save = container.querySelector<HTMLButtonElement>('button[type="submit"]')!;
  const unmount = async () => {
    await React.act(async () => root.unmount());
    container.remove();
  };
  return { container, field, save, unmount };
}

// First in the file: later tests find the list in the cache.
void test("a slow first list shows its progress, counted from the prefetch", async () => {
  const { expectedWait, rememberWait } = await import("@/shared/lib/wait-estimate");
  const key = "first-load:settings:secrets";
  // The last read was slow, so the forecast shows the progress at once.
  rememberWait(key, 20_000);
  let answer: () => void = () => {};
  listWait = new Promise((done) => (answer = done));
  prefetchSavedSecrets();
  // The tab opens 6 s after the prefetch started.
  const realNow = Date.now.bind(Date);
  mock.method(Date, "now", () => realNow() + 6000);
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  const line = () => container.querySelector("[role=progressbar]");
  try {
    await React.act(async () => root.render(<SavedSecretsSection />));
    assert.ok(line(), "14 more seconds are worth a progress line");
    assert.ok(!line()!.closest("[role=status]"));
    await React.act(async () => {
      answer();
      await new Promise((done) => setTimeout(done, 5));
    });
    assert.ok(!line());
    const learned = expectedWait(key);
    assert.ok(learned !== null && learned >= 6000 && learned < 20_000, "the time before the open counts");
  } finally {
    listWait = null;
    mock.restoreAll();
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("a list that was empty waits in the shape of its empty state", async () => {
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  const emptyPlace = () => container.querySelector('[aria-hidden="true"].invisible');
  const adds = () =>
    [...container.querySelectorAll("button")].filter(
      (el) => (el.getAttribute("aria-label") ?? el.textContent) === "Add secret",
    );
  let answer: () => void = () => {};
  listWait = new Promise((done) => (answer = done));
  try {
    for (const rows of [0, 2]) {
      forgetResource("settings:secrets");
      rememberLayout("settings:secrets", rows);
      // A new key makes a new mount, as an open of the tab does.
      await React.act(async () => root.render(<SavedSecretsSection key={rows} />));
      assert.equal(emptyPlace() !== null, rows === 0);
      assert.equal(adds().length, 1);
      assert.equal(adds()[0]!.closest(".invisible") !== null, rows === 0);
    }
  } finally {
    answer();
    listWait = null;
    await React.act(async () => root.unmount());
    container.remove();
    resetLayoutHintsForTests();
    forgetResource("settings:secrets");
  }
});

void test("a secret with no host can be saved and sends no host (SKY-994)", async () => {
  saved = [];
  puts.length = 0;
  const { field, save, unmount } = await mount();
  try {
    await React.act(async () => {
      type(field("saved-secret-name"), "MAPS_KEY");
      type(field("saved-secret-value"), "test-value");
    });
    assert.equal(save.disabled, false);
    await React.act(async () => save.click());
    assert.equal(puts.length, 1);
    assert.deepEqual(puts[0]!.allowed_hosts, []);
  } finally {
    await unmount();
  }
});

void test("saving a name again with no host keeps its approved hosts (SKY-994)", async () => {
  saved = [{ id: "s-1", name: "MAPS_KEY", allowed_hosts: ["maps.googleapis.com"] } as SavedSecret];
  puts.length = 0;
  const { field, save, unmount } = await mount();
  try {
    await React.act(async () => {
      type(field("saved-secret-name"), "MAPS_KEY");
      type(field("saved-secret-value"), "test-value");
    });
    await React.act(async () => save.click());
    assert.deepEqual(puts[0]!.allowed_hosts, ["maps.googleapis.com"]);
  } finally {
    await unmount();
  }
});

void test("a host that is not a host name disables Save (SKY-994)", async () => {
  saved = [];
  puts.length = 0;
  const { field, save, unmount } = await mount();
  try {
    await React.act(async () => {
      type(field("saved-secret-name"), "MAPS_KEY");
      type(field("saved-secret-value"), "test-value");
      type(field("saved-secret-host"), "bad host");
    });
    assert.equal(save.disabled, true);
    const invalid = () => field("saved-secret-host").getAttribute("aria-invalid");
    assert.equal(invalid(), null, "the user still types");
    await leave(field("saved-secret-host"));
    assert.equal(invalid(), "true");
    await React.act(async () => {
      type(field("saved-secret-host"), "Maps.GoogleAPIs.com.");
    });
    assert.equal(save.disabled, false);
    await React.act(async () => save.click());
    assert.deepEqual(puts[0]!.allowed_hosts, ["maps.googleapis.com"]);
  } finally {
    await unmount();
  }
});

void test("a wrong name turns red when the user leaves it, and a new form starts clean", async () => {
  saved = [];
  const { container, field, unmount } = await mount();
  try {
    const name = () => field("saved-secret-name");
    const reason = () => container.querySelector("#saved-secret-name-reason")?.textContent ?? "";
    await React.act(async () => type(name(), "2_KEY"));
    assert.equal(name().getAttribute("aria-invalid"), null);
    assert.equal(reason(), "");
    await leave(name());
    assert.equal(name().getAttribute("aria-invalid"), "true");
    assert.ok(reason());
    assert.equal(name().getAttribute("aria-describedby"), "saved-secret-name-reason");
    await React.act(async () => type(name(), " MAPS_KEY "));
    assert.equal(name().value, "MAPS_KEY", "pasted spaces go");
    assert.equal(reason(), "");

    await React.act(async () => type(name(), "2_KEY"));
    await leave(name());
    await React.act(async () => button(container, "Cancel").click());
    await React.act(async () => button(container, "Add secret").click());
    await React.act(async () => type(name(), "3_KEY"));
    assert.equal(name().getAttribute("aria-invalid"), null);
  } finally {
    await unmount();
  }
});

void test("Enter in a field with a bad value shows the reason", async () => {
  saved = [];
  const { field, unmount } = await mount();
  try {
    const enter = (input: HTMLInputElement) =>
      React.act(async () => {
        input.dispatchEvent(
          new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
        );
      });
    for (const [id, bad] of [
      ["saved-secret-name", "2_KEY"],
      ["saved-secret-host", "not a host!"],
    ] as const) {
      await React.act(async () => type(field(id), bad));
      assert.equal(field(id).getAttribute("aria-invalid"), null);
      await enter(field(id));
      assert.equal(field(id).getAttribute("aria-invalid"), "true", id);
    }
  } finally {
    await unmount();
  }
});

void test("Edit fills the name and every host, and saving replaces the hosts", async () => {
  saved = [
    {
      id: "s-1",
      name: "MAPS_KEY",
      allowed_hosts: ["maps.googleapis.com", "*.example.com"],
    } as SavedSecret,
  ];
  puts.length = 0;
  const { container, field, unmount } = await mount();
  try {
    await React.act(async () => button(container, "Cancel").click());
    assert.equal(container.querySelector("form"), null);
    await React.act(async () => button(container, "Edit MAPS_KEY").click());
    assert.equal(field("saved-secret-name").value, "MAPS_KEY");
    assert.equal(field("saved-secret-host").value, "maps.googleapis.com, *.example.com");
    assert.equal(field("saved-secret-value").value, "");
    await React.act(async () => {
      type(field("saved-secret-value"), "new-value");
      type(field("saved-secret-host"), "*.example.com, *.api.example.com");
    });
    await React.act(async () =>
      container.querySelector<HTMLButtonElement>('button[type="submit"]')!.click(),
    );
    assert.deepEqual(puts[0], {
      name: "MAPS_KEY",
      value: "new-value",
      allowed_hosts: ["*.example.com", "*.api.example.com"],
    });
    assert.equal(container.querySelector("form"), null);
  } finally {
    await unmount();
  }
});

void test("a wide host such as *.com disables Save (SKY-1024)", async () => {
  saved = [];
  puts.length = 0;
  const { field, save, unmount } = await mount();
  try {
    for (const host of [
      "*",
      "*.com",
      "localhost",
      "api\\d+\\.example\\.com",
      "re:.*",
      "api.example.com, *.com",
    ]) {
      await React.act(async () => {
        type(field("saved-secret-name"), "MAPS_KEY");
        type(field("saved-secret-value"), "test-value");
        type(field("saved-secret-host"), host);
      });
      assert.equal(save.disabled, true, host);
    }
  } finally {
    await unmount();
  }
});

void test("several hosts and a regex save as one list", async () => {
  saved = [];
  puts.length = 0;
  const { field, save, unmount } = await mount();
  try {
    await React.act(async () => {
      type(field("saved-secret-name"), "API_KEY");
      type(field("saved-secret-value"), "test-value");
      type(field("saved-secret-host"), "Maps.GoogleAPIs.com, re:(eu|us)-api\\.example\\.com");
    });
    assert.equal(save.disabled, false);
    await React.act(async () => save.click());
    assert.deepEqual(puts[0]!.allowed_hosts, [
      "maps.googleapis.com",
      "re:(eu|us)-api\\.example\\.com",
    ]);
  } finally {
    await unmount();
  }
});

void test("Edit marks the row, and the host hint sits in a popover button and the input's description", async () => {
  saved = [{ id: "s-1", name: "MAPS_KEY", allowed_hosts: ["maps.googleapis.com"] } as SavedSecret];
  puts.length = 0;
  const { container, field, unmount } = await mount();
  try {
    const row = () => button(container, "Edit MAPS_KEY").closest("li")!;
    assert.equal(row().classList.contains("bg-muted/60"), false);
    await React.act(async () => button(container, "Edit MAPS_KEY").click());
    assert.equal(row().classList.contains("bg-muted/60"), true);
    button(container, "About hosts");
    const hint = container.querySelector("#saved-secret-host-hint");
    assert.ok(hint);
    assert.ok(hint.classList.contains("sr-only"));
    assert.match(hint.textContent ?? "", /only to these hosts/);
    assert.equal(
      field("saved-secret-host")
        .getAttribute("aria-describedby")
        ?.includes("saved-secret-host-hint"),
      true,
    );
  } finally {
    await unmount();
  }
});

/** Send a pointer event the way a mouse or a finger does. */
function pointer(
  target: Element,
  type: "pointerover" | "pointerout",
  pointerType: string,
  relatedTarget: Element | null,
) {
  const event = new dom.window.MouseEvent(type, { bubbles: true, relatedTarget });
  Object.defineProperty(event, "pointerType", { value: pointerType });
  target.dispatchEvent(event);
}

void test("the host popover opens on mouse hover, a click pins or unpins it, a touch hover does nothing, and focus stays", async () => {
  saved = [];
  const { container, field, unmount } = await mount();
  try {
    const info = button(container, "About hosts");
    const shown = () =>
      document.body.textContent?.includes("only to these hosts") &&
      !!document.querySelector("[data-radix-popper-content-wrapper]");
    field("saved-secret-host").focus();
    await React.act(async () => pointer(info, "pointerover", "touch", null));
    assert.equal(shown(), false);
    await React.act(async () => pointer(info, "pointerover", "mouse", null));
    assert.equal(shown(), true);
    await React.act(async () => pointer(info, "pointerout", "mouse", field("saved-secret-host")));
    // Radix moves focus on close in a timer after the content unmounts, so wait for it.
    await new Promise((resolve) => setTimeout(resolve, 50));
    assert.equal(shown(), false);
    assert.equal(
      document.activeElement === field("saved-secret-host"),
      true,
      "focus left the host field",
    );
    // A click after a hover pins the hint: the mouse can leave and the hint stays.
    await React.act(async () => pointer(info, "pointerover", "mouse", null));
    await React.act(async () => info.click());
    await React.act(async () => pointer(info, "pointerout", "mouse", field("saved-secret-host")));
    assert.equal(shown(), true);
    // A second click (also a keyboard press) closes it.
    await React.act(async () => info.click());
    await new Promise((resolve) => setTimeout(resolve, 50));
    assert.equal(shown(), false);
    await React.act(async () => info.click());
    assert.equal(shown(), true);
  } finally {
    await unmount();
  }
});

const NETWORK: SavedSecret = {
  id: "s-1",
  name: "API",
  allowed_hosts: ["api.example.com"],
  header: "X-Api-Key",
  created_at: "",
  updated_at: "",
};

void test("a network secret is saved with its header (SKY-1408)", async () => {
  saved = [];
  puts.length = 0;
  const { field, save, unmount } = await mount();
  try {
    await React.act(async () => {
      type(field("saved-secret-name"), "API");
      type(field("saved-secret-value"), "Bearer test-value");
      type(field("saved-secret-host"), "api.example.com");
      type(field("saved-secret-header"), " Authorization ");
    });
    await React.act(async () => save.click());
    assert.deepEqual(puts, [
      {
        name: "API",
        value: "Bearer test-value",
        allowed_hosts: ["api.example.com"],
        header: "Authorization",
      },
    ]);
  } finally {
    await unmount();
  }
});

void test("the list shows the header, and a new value for the name keeps it (SKY-1408)", async () => {
  saved = [NETWORK];
  puts.length = 0;
  const { container, field, save, unmount } = await mount();
  try {
    assert.match(container.textContent ?? "", /X-Api-Key → api\.example\.com/);
    await React.act(async () => {
      type(field("saved-secret-name"), "API");
      type(field("saved-secret-value"), "new-value");
    });
    await React.act(async () => save.click());
    assert.equal(puts[0]!.header, "X-Api-Key");
    assert.deepEqual(puts[0]!.allowed_hosts, ["api.example.com"]);
  } finally {
    await unmount();
  }
});

for (const [change, sent] of [
  [null, "X-Api-Key"],
  ["", undefined],
] as const) {
  void test(`an edit of a network secret sends the header ${sent ?? "that the user removed as none"} (SKY-1408)`, async () => {
    saved = [NETWORK];
    puts.length = 0;
    const { container, field, unmount } = await mount();
    try {
      await React.act(async () => button(container, "Edit API").click());
      assert.equal(field("saved-secret-header").value, "X-Api-Key");
      await React.act(async () => {
        type(field("saved-secret-value"), "new-value");
        if (change !== null) type(field("saved-secret-header"), change);
      });
      await React.act(async () =>
        container.querySelector<HTMLButtonElement>('button[type="submit"]')!.click(),
      );
      assert.equal(puts[0]!.header, sent);
    } finally {
      await unmount();
    }
  });
}

for (const [detail, code, rule] of [
  ["Use exact host names.", "secrets.network_host", "A network secret needs exact hosts."],
  ["test-value is not allowed.", "validation.error", null],
] as const) {
  void test(`a refused save ${rule ? "shows the rule" : "hides the server's words"}: ${code}`, async () => {
    saved = [];
    refusal = { detail, code };
    const { container, field, save, unmount } = await mount();
    try {
      await React.act(async () => {
        type(field("saved-secret-name"), "API");
        type(field("saved-secret-value"), "test-value");
      });
      await React.act(async () => save.click());
      const status = container.querySelector('p[role="status"]')?.textContent ?? "";
      assert.ok(status);
      if (rule) assert.ok(status.startsWith(rule), status);
      assert.equal(status.includes(detail), false, status);
      assert.equal(container.textContent?.includes("test-value"), false);
    } finally {
      refusal = null;
      await unmount();
    }
  });
}

void test("Add stays when the read after the first save fails", async () => {
  saved = [];
  const { container, field, save, unmount } = await mount();
  try {
    await React.act(async () => {
      type(field("saved-secret-name"), "MAPS_KEY");
      type(field("saved-secret-value"), "test-value");
    });
    listFails = true;
    await React.act(async () => save.click());
    assert.equal(container.querySelector("form"), null);
    button(container, "Add secret");
  } finally {
    listFails = false;
    await unmount();
  }
});

const three = () =>
  ["ALPHA_KEY", "BETA_KEY", "GAMMA_KEY"].map((name, i) => ({
    ...NETWORK,
    id: `d-${i + 1}`,
    name,
    updated_at: "2026-12-01T00:00:00Z",
  }));

let start = Date.now();
/** Mount the section with the messages, and delete BETA_KEY. */
async function mountDeleted() {
  saved = three();
  deleteStatus = 200;
  deletes.length = 0;
  puts.length = 0;
  // The messages of the tests before this one.
  toast.dismiss();
  mock.timers.enable({ apis: ["setInterval", "Date"], now: (start += 3_600_000) });
  const host = document.createElement("div");
  document.body.append(host);
  const messages = createRoot(host);
  await React.act(async () => messages.render(<ToastContainer />));
  const view = await mount();
  const settle = () =>
    React.act(async () => {
      for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setTimeout(resolve, 5));
    });
  const names = () =>
    [...view.container.querySelectorAll("li")].map((li) => li.textContent!.match(/[A-Z]+_KEY/)![0]);
  const message = () => host.querySelector<HTMLElement>('.Toastify__toast[data-in="true"]');
  // A mouse click: a click from a key moves the focus to Undo, and that stops the clock.
  await React.act(async () => {
    button(view.container, "Delete BETA_KEY").dispatchEvent(
      new dom.window.MouseEvent("click", { bubbles: true, detail: 1 }),
    );
  });
  await settle();
  return {
    ...view,
    settle,
    names,
    message,
    timeEnds: async () => {
      await React.act(async () => {
        for (let i = 0; i < 40; i += 1) mock.timers.tick(200);
      });
      await settle();
    },
    end: async () => {
      await React.act(async () => {
        cancelHeldDeletes();
        toast.dismiss();
      });
      await view.unmount();
      await React.act(async () => messages.unmount());
      host.remove();
      mock.timers.reset();
    },
  };
}

void test("a delete says that the secret still works, and a new list read does not bring the row back", async () => {
  const view = await mountDeleted();
  try {
    assert.deepEqual(view.names(), ["ALPHA_KEY", "GAMMA_KEY"]);
    assert.match(
      view.message()!.textContent!,
      /BETA_KEY.* will be deleted\. It works until this message closes\./,
    );
    await React.act(async () => {
      await prefetchResource("settings:secrets", listSavedSecrets, true);
    });
    await view.settle();
    assert.deepEqual(view.names(), ["ALPHA_KEY", "GAMMA_KEY"]);
    assert.deepEqual(deletes, []);
    await React.act(async () => button(view.message()!, "Undo").click());
    assert.deepEqual(view.names(), ["ALPHA_KEY", "BETA_KEY", "GAMMA_KEY"]);
    assert.deepEqual(deletes, []);
  } finally {
    await view.end();
  }
});

void test("the delete goes out when the message closes, also with the section closed", async () => {
  const view = await mountDeleted();
  try {
    await view.unmount();
    await view.timeEnds();
    assert.deepEqual(deletes, ["d-2"]);
  } finally {
    await view.end();
  }
});

void test("a refused delete puts the secret back in its place", async () => {
  const view = await mountDeleted();
  try {
    deleteStatus = 500;
    await view.timeEnds();
    assert.deepEqual(deletes, ["d-2"]);
    assert.deepEqual(view.names(), ["ALPHA_KEY", "BETA_KEY", "GAMMA_KEY"]);
    assert.equal(view.message()?.classList.contains("Toastify__toast--error"), true);
  } finally {
    await view.end();
  }
});

void test("a new secret with the same name takes the delete back", async () => {
  const view = await mountDeleted();
  try {
    await React.act(async () => {
      type(view.field("saved-secret-name"), "BETA_KEY");
      type(view.field("saved-secret-value"), "new-value");
    });
    await React.act(async () => view.save.click());
    await view.settle();
    assert.equal(puts.length, 1);
    assert.equal(puts[0]!.header, undefined, "the deleted secret gives no header to the new one");
    assert.deepEqual(puts[0]!.allowed_hosts, []);
    assert.equal(view.message()?.textContent?.includes("will be deleted") ?? false, false);
    assert.deepEqual(deletes, []);
    assert.deepEqual(view.names(), ["ALPHA_KEY", "BETA_KEY", "GAMMA_KEY"]);
  } finally {
    await view.end();
  }
});

void test("a save of the same name that fails leaves the delete as it was", async () => {
  const view = await mountDeleted();
  try {
    refusal = { detail: "no", code: "secrets.any" };
    await React.act(async () => {
      type(view.field("saved-secret-name"), "BETA_KEY");
      type(view.field("saved-secret-value"), "new-value");
    });
    await React.act(async () => view.save.click());
    await view.settle();
    assert.equal(puts.length, 1);
    assert.deepEqual(view.names(), ["ALPHA_KEY", "GAMMA_KEY"]);
    assert.match(view.message()!.textContent!, /will be deleted/);
    await view.timeEnds();
    assert.deepEqual(deletes, ["d-2"]);
  } finally {
    refusal = null;
    await view.end();
  }
});

void test("a secret that another page saved again in the undo time stays", async () => {
  const view = await mountDeleted();
  try {
    saved = saved.map((secret) =>
      secret.id === "d-2" ? { ...secret, updated_at: "2026-12-02T00:00:00Z" } : secret,
    );
    await view.timeEnds();
    assert.deepEqual(deletes, []);
    assert.deepEqual(view.names(), ["ALPHA_KEY", "BETA_KEY", "GAMMA_KEY"]);
  } finally {
    await view.end();
  }
});
