import fs from "node:fs";
import path from "node:path";
import { transformSync } from "esbuild";
import { beforeEach, describe, expect, it } from "vitest";
import en from "../src/renderer/locales/en.json";

// The renderer touches the DOM when it loads, so the test takes the functions of the
// no-connection page out of its source and runs them on fakes. The game itself is not run here.
const source = fs.readFileSync(path.join(__dirname, "..", "src", "renderer", "onboarding.ts"), "utf8");
const NAMES = ["showsOffline", "show", "showOver", "startOfflinePage", "endOfflinePage"];
const code = NAMES.map((name) => {
  const match = new RegExp(`\\nfunction ${name}\\([\\s\\S]*?\\n}\\n`).exec(source);
  if (!match) throw new Error(`onboarding.ts has no function ${name}`);
  if (name !== "show") return match[0];
  // The setup view comes after this call and is not part of this test.
  const end = "\n  endOfflinePage();\n";
  expect(match[0]).toContain(end);
  return `${match[0].split(end)[0]}${end}}\n`;
}).join("");

type Tell = (state: { status: string; night: boolean }) => void;

function fakeElement() {
  const classes = new Set<string>();
  return {
    hidden: true,
    textContent: "",
    dataset: {},
    classList: { toggle: (name: string, on: boolean) => (on ? classes.add(name) : classes.delete(name)), remove: (name: string) => classes.delete(name) },
    classes,
    focused: 0,
    focus() {
      this.focused++;
    },
    setAttribute() {},
    toggleAttribute() {},
    replaceChildren() {},
  };
}

function page(reduced = false) {
  const elements = new Map<string, ReturnType<typeof fakeElement>>();
  const get = (id: string) => {
    if (!elements.has(id)) elements.set(id, fakeElement());
    return elements.get(id)!;
  };
  const live = { games: 0, faces: 0, spins: 0 };
  let tell: Tell = () => {};
  const during = (what: keyof typeof live) => {
    live[what]++;
    let ended = false;
    return () => {
      if (!ended) live[what]--;
      ended = true;
    };
  };
  const heights: number[] = [];
  const scope: Record<string, unknown> = {
    document: { body: fakeElement(), getElementById: get },
    window: {
      matchMedia: () => ({ matches: reduced }),
      skynetDesktop: { fit: (height: number) => heights.push(height) },
    },
    startGame: (screen: unknown, _canvas: unknown, onChange: Tell) => {
      // The game gives the focus back to this element after a restart.
      expect(screen).toBe(get("offline"));
      tell = onChange;
      return { destroy: during("games") };
    },
    showFace: () => during("faces"),
    spinRestart: () => during("spins"),
    pixelSvg: () => ({}),
    signInCard: () => [],
    signInHeight: () => 1,
    t: (key: keyof typeof en) => en[key],
    setup: fakeElement(),
    offlinePage: get("offline"),
    offlineRetry: get("offline-retry"),
    offlineOver: get("offline-over"),
    offlineRestart: get("offline-restart"),
    offlineFace: {},
    offlineGame: null,
    stopFace: () => {},
    endSpin: () => {},
    emailOffline: false,
    onSignInScreen: false,
    welcomeDone: true,
    signInCardKey: "",
    WELCOME_HEIGHT: 2,
    OFFLINE_HEIGHT: 3,
  };
  const all = new Proxy(scope, { has: (_, name) => typeof name === "string" && !NAMES.includes(name) });
  const { show } = new Function("scope", `with (scope) { ${transformSync(code, { loader: "ts" }).code}; return { show }; }`)(all) as {
    show: (state: { kind: string; signIn?: string }) => void;
  };
  return { show, get, live, heights, tell: (status: string, night = false) => tell({ status, night }) };
}

const OFFLINE = { kind: "sign_in", signIn: "unreachable" };
const SIGNED_OUT = { kind: "sign_in", signIn: "signed_out" };
const NONE = { games: 0, faces: 0, spins: 0 };

describe("no-connection page", () => {
  let view: ReturnType<typeof page>;
  beforeEach(() => {
    view = page();
  });

  it("starts one game and takes the focus once", () => {
    view.show(OFFLINE);
    view.show(OFFLINE);
    expect(view.get("offline").hidden).toBe(false);
    expect(view.live).toEqual({ games: 1, faces: 1, spins: 0 });
    expect(view.get("offline").focused).toBe(1);
    expect(view.heights).toEqual([3, 3]);
  });

  it("stops all that moves and clears the end of a run when the connection returns", () => {
    view.show(OFFLINE);
    view.tell("over", true);
    expect(view.live.spins).toBe(1);
    expect(view.get("offline-status").textContent).toBe(en["offline.over"]);
    view.show(SIGNED_OUT);
    expect(view.live).toEqual(NONE);
    expect(view.get("offline").hidden).toBe(true);
    expect(view.get("offline-over").hidden).toBe(true);
    expect(view.get("offline-status").textContent).toBe("");
    expect(view.get("offline").classes.size).toBe(0);
  });

  it.each([SIGNED_OUT, { kind: "starting" }])("starts again on the next loss after %o", (between) => {
    view.show(OFFLINE);
    view.show(between);
    expect(view.live).toEqual(NONE);
    view.show(OFFLINE);
    expect(view.live.games).toBe(1);
    expect(view.get("offline").focused).toBe(2);
  });

  it("has no game with reduced motion and gives the focus to the button", () => {
    view = page(true);
    view.show(OFFLINE);
    expect(view.live.games).toBe(0);
    expect(view.get("offline-retry").focused).toBe(1);
    expect(view.heights).toEqual([2]);
  });
});
