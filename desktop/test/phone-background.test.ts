import type { NativeImage, Tray } from "electron";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import messages from "../src/main/generated/messages.json";
import { createTray, PhoneBackground, trayIcon, trayTexts } from "../src/main/phone-background";

const ON = { enabled: true };
const OFF = { enabled: false };

/** One app with its window. `close` does what Electron does: ask, then close the window when nobody holds it. */
function setup(first: unknown = ON) {
  const backend = { answer: first };
  const win = {
    visible: true,
    exists: true,
    fullScreen: false,
    minimized: false,
    leave: () => {},
    close: () => {
      let held = false;
      background.onClose({ preventDefault: () => (held = true) });
      if (!held) win.exists = false;
      return held;
    },
    focus: vi.fn(),
    hide: vi.fn(() => void (win.visible = false)),
    show: vi.fn(() => void (win.visible = true)),
    isFullScreen: () => win.fullScreen,
    isMinimized: () => win.minimized,
    restore: vi.fn(() => void (win.minimized = false)),
    setFullScreen: vi.fn(),
    once: (_event: string, run: () => void) => void (win.leave = run),
  };
  const trays = new Set<object>();
  const tray = { actions: { open: () => {}, quit: () => {} }, fails: false, waiting: undefined as boolean | undefined, gate: Promise.resolve() };
  const quit = vi.fn();
  const onHide = vi.fn();
  const read = vi.fn(async () => {
    if (backend.answer instanceof Error) throw backend.answer;
    return backend.answer as { enabled: boolean } | null;
  });
  const background = new PhoneBackground({
    window: () => (win.exists ? (win as never) : null),
    read,
    showTray: async (actions) => {
      await tray.gate;
      if (tray.fails) throw new Error("no tray");
      tray.actions = actions;
      const shown = { destroy: () => void trays.delete(shown), setWaiting: (on: boolean) => void (tray.waiting = on) };
      trays.add(shown);
      return shown;
    },
    onHide,
    quit,
    log: () => {},
  });
  return { background, backend, win, trays, tray, quit, onHide, read };
}
const wait = (ms = 0) => vi.advanceTimersByTimeAsync(ms);

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

describe("PhoneBackground", () => {
  it("stays in the tray while phone control waits for the approval, and the tray says so", async () => {
    const waiting = { ...ON, connection: "unapproved" };
    const { background, backend, win, tray, trays, quit } = setup(waiting);
    await background.refresh();
    expect(win.close()).toBe(true);
    await wait();
    expect([win.visible, trays.size, tray.waiting]).toEqual([false, 1, true]);
    // The browser answer connects the computer, and later a person removes it on the web.
    for (const [answer, says] of [[{ ...ON, connection: "online" }, false], [new Error("no answer"), false], [waiting, true]] as const) {
      backend.answer = answer;
      await wait(15_000);
      expect([trays.size, tray.waiting]).toEqual([1, says]);
    }
    expect(quit).not.toHaveBeenCalled();
  });

  it("opens the window when the backend failed, and its close then quits", async () => {
    const { background, backend, win, trays } = setup();
    await background.refresh();
    expect(win.close()).toBe(true);
    await wait();
    // A silence is no failure.
    backend.answer = new Error("no answer");
    await wait(60_000);
    expect([win.visible, trays.size]).toEqual([false, 1]);
    background.stackFailed();
    expect([win.visible, trays.size]).toEqual([true, 0]);
    expect(win.close()).toBe(false);
  });

  it.each([
    ["phone control is off", OFF],
    ["the backend does not run", null],
    ["the backend does not know phone control", {}],
  ])("lets the window close at once while %s", async (_name, answer) => {
    const { background, win, trays, read } = setup(answer);
    // Also before the first answer.
    expect(win.close()).toBe(false);
    win.exists = true;
    await background.refresh();
    expect(win.close()).toBe(false);
    await wait(60_000);
    expect(trays.size).toBe(0);
    expect(read).toHaveBeenCalledOnce();
  });

  it("hides the window with phone control on, and opens it again from the tray", async () => {
    const { background, win, trays, tray, quit, onHide } = setup();
    await background.refresh();
    expect(win.close()).toBe(true);
    await wait();
    expect([win.exists, win.visible, trays.size, onHide.mock.calls.length]).toEqual([true, false, 1, 1]);
    await wait(60_000);
    expect(quit).not.toHaveBeenCalled();
    win.minimized = true;
    tray.actions.open();
    expect([win.visible, win.minimized, trays.size]).toEqual([true, false, 0]);
    expect(win.focus).toHaveBeenCalledOnce();
    // An open window needs no more questions, and a second "open" changes nothing.
    background.open();
    expect(win.show).toHaveBeenCalledOnce();
    // It hides again the next time.
    expect(win.close()).toBe(true);
    await wait();
    expect([win.visible, trays.size]).toEqual([false, 1]);
  });

  it("asks one time for two quick closes", async () => {
    const { background, win, trays } = setup();
    await background.refresh();
    expect([win.close(), win.close()]).toEqual([true, true]);
    await wait();
    expect(trays.size).toBe(1);
  });

  it("quits when phone control goes off and no window is open, and not when the backend is silent", async () => {
    const { background, backend, win, quit } = setup();
    await background.refresh();
    win.close();
    await wait();
    backend.answer = new Error("no answer");
    await wait(300_000);
    backend.answer = null;
    await wait(300_000);
    expect(quit).not.toHaveBeenCalled();
    backend.answer = OFF;
    await wait(15_000);
    expect(quit).toHaveBeenCalledOnce();
  });

  it("quits when the page turned phone control off just before the window closed", async () => {
    const { background, backend, win, quit } = setup();
    await background.refresh();
    backend.answer = OFF;
    win.close();
    await wait();
    expect(quit).toHaveBeenCalledOnce();
  });

  it("hides after a dialog turned phone control on", async () => {
    const { background, backend, win } = setup(OFF);
    await background.refresh();
    backend.answer = ON;
    await background.refresh();
    expect(win.close()).toBe(true);
  });

  it("closes each window once the app quits, an update installs or the session ends", async () => {
    const { background, win, trays, quit } = setup();
    await background.refresh();
    win.close();
    await wait();
    background.end();
    expect(trays.size).toBe(0);
    expect(win.close()).toBe(false);
    await background.refresh();
    await wait(60_000);
    expect(win.close()).toBe(false);
    expect(quit).not.toHaveBeenCalled();
  });

  it("leaves no tray when the app quits or a link opens the window while the tray is on its way", async () => {
    for (const way of ["end", "open"] as const) {
      const { background, win, trays, tray } = setup();
      await background.refresh();
      let ready: () => void = () => {};
      tray.gate = new Promise((resolve) => (ready = resolve));
      win.close();
      background[way]();
      ready();
      await wait();
      expect([trays.size, win.visible]).toEqual([0, true]);
    }
  });

  it("closes the window as before when the system gives no tray", async () => {
    const { background, win, tray } = setup();
    await background.refresh();
    tray.fails = true;
    win.close();
    await wait();
    expect(win.exists).toBe(false);
  });

  it("leaves full screen before it hides the window", async () => {
    const { background, win, tray } = setup();
    await background.refresh();
    win.fullScreen = true;
    win.close();
    await wait();
    expect(win.setFullScreen).toHaveBeenCalledWith(false);
    expect(win.hide).not.toHaveBeenCalled();
    win.leave();
    expect(win.visible).toBe(false);
    // The person opens the window before the animation ends.
    tray.actions.open();
    win.close();
    await wait();
    tray.actions.open();
    win.leave();
    expect(win.visible).toBe(true);
  });

  it("drops an answer that is older than the last question", async () => {
    const answers: ((value: { enabled: boolean }) => void)[] = [];
    const { background, read, win } = setup();
    read.mockImplementation(() => new Promise((resolve) => answers.push(resolve)));
    const asked = [background.refresh(), background.refresh()];
    answers[1](OFF);
    answers[0](ON);
    await Promise.all(asked);
    expect(win.close()).toBe(false);
  });
});

describe("the tray", () => {
  const show = (platform: "darwin" | "win32") => {
    const made = { menu: [] as { label?: string; enabled?: boolean; click?: () => void }[], tip: "", click: undefined as (() => void) | undefined };
    class FakeTray {
      setToolTip = (tip: string) => void (made.tip = tip);
      setContextMenu = (menu: never) => void (made.menu = menu);
      on = (_event: string, run: () => void) => void (made.click = run);
      destroy = () => {};
    }
    const actions = { open: vi.fn(), quit: vi.fn() };
    const tray = createTray({ Tray: FakeTray as unknown as new () => Tray, Menu: { buildFromTemplate: (items) => items as never } }, {} as NativeImage, trayTexts("en", "Skynet"), actions, platform);
    return { made, actions, tray };
  };

  it("has a way to open the window and a Quit, and says why the app still runs", () => {
    const { made, actions, tray } = show("darwin");
    expect(made.menu.map(({ label }) => label)).toEqual(["Phone control is on, so Skynet runs with no window", undefined, "Open Skynet", "Quit Skynet"]);
    expect(made.tip).toBe(made.menu[0].label);
    // The rest of the menu stays.
    tray.setWaiting(true);
    expect(made.tip).toBe("Phone control waits for your approval. Skynet runs with no window");
    expect(made.menu.map(({ label }) => label)).toEqual([made.tip, undefined, "Open Skynet", "Quit Skynet"]);
    made.menu[2].click?.();
    made.menu[3].click?.();
    expect([actions.open.mock.calls.length, actions.quit.mock.calls.length]).toEqual([1, 1]);
    // On a Mac the click opens the menu.
    expect(made.click).toBeUndefined();
    const windows = show("win32");
    windows.made.click?.();
    expect(windows.actions.open).toHaveBeenCalledOnce();
  });

  it("speaks the language of the web app", () => {
    expect(trayTexts("he", "Skynet").quit).toBe("יציאה מ־Skynet");
    expect(trayTexts("fr-CA", "Skynet Staging").open).toBe("Ouvrir Skynet Staging");
    expect(trayTexts("fr-BE", "Skynet")).toEqual(trayTexts("fr", "Skynet"));
    expect(trayTexts("zh-CN", "Skynet")).toEqual(trayTexts("zh-Hans", "Skynet"));
    expect(trayTexts("nl", "Skynet")).toEqual(trayTexts("en", "Skynet"));
    for (const language of Object.keys(messages)) {
      for (const text of Object.values(trayTexts(language, "Skynet"))) expect(text).toMatch(/Skynet(?!.*[{}])/);
    }
  });

  it("draws a sharp icon for each screen", () => {
    const sizes: unknown[] = [];
    const image = { crop: () => image, resize: ({ width }: { width: number }) => ({ toPNG: () => Buffer.from([width]) }) };
    const empty = { addRepresentation: ({ scaleFactor, width }: { scaleFactor: number; width: number }) => sizes.push([scaleFactor, width]) };
    const images = { createFromPath: () => image, createEmpty: () => empty } as never;
    trayIcon(images, "dock.png", "darwin");
    trayIcon(images, "dock.png", "win32");
    expect(sizes).toEqual([[1, 18], [2, 36], [1, 16], [2, 32]]);
  });
});
