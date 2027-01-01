import { contextBridge, ipcRenderer, webFrame, webUtils, type IpcRendererEvent } from "electron";
import { isWayland } from "../main/platform/wayland";
import type { HelpDetails } from "../main/help-details";
import type { UpdateChannel, UpdateSnapshot } from "../main/update-state";

// The same window later shows the web app from http://127.0.0.1; the bridge
// exists only on the bundled onboarding page.
if (window.location.protocol === "file:") {
  contextBridge.exposeInMainWorld("skynetDesktop", {
    getState: () => ipcRenderer.invoke("onboarding:get-state"),
    recheck: () => ipcRenderer.invoke("onboarding:recheck"),
    chooseCopy: (choice: "keep" | "replace" | "empty") => ipcRenderer.invoke("onboarding:copy-choice", choice),
    fit: (height: number) => ipcRenderer.invoke("onboarding:fit", height),
    openLogs: () => ipcRenderer.invoke("onboarding:open-logs"),
    copyLogs: () => ipcRenderer.invoke("onboarding:copy-logs"),
    signIn: (provider?: "google" | "github") => ipcRenderer.invoke("onboarding:sign-in", provider),
    emailStart: (email: string) => ipcRenderer.invoke("onboarding:email-start", email),
    emailVerify: (input: { email: string; code: string; totpCode?: string; recoveryCode?: string }) =>
      ipcRenderer.invoke("onboarding:email-verify", input),
    onState: (listener: (state: unknown) => void) => {
      const handler = (_event: IpcRendererEvent, state: unknown) => listener(state);
      ipcRenderer.on("onboarding:state", handler);
      return () => ipcRenderer.removeListener("onboarding:state", handler);
    },
  });
} else {
  // Only the local web app gets the folder actions. The main process also
  // checks the sender's exact origin (with its port) on every call.
  if (window.location.protocol === "http:" && window.location.hostname === "127.0.0.1") {
    type ConnectorsChange = {
      status: "authorized" | "failed";
      connection: string | null;
      handle: string | null;
      error: string | null;
    };
    const connectorsListeners = new Set<(change: ConnectorsChange) => void>();
    let pendingConnectorsChange: ConnectorsChange | null = null;
    ipcRenderer.on("connectors:changed", (_event: IpcRendererEvent, raw: Partial<ConnectorsChange> | null) => {
      if (raw?.status !== "authorized" && raw?.status !== "failed") return;
      const change: ConnectorsChange = {
        status: raw.status,
        connection: typeof raw.connection === "string" ? raw.connection : null,
        handle: typeof raw.handle === "string" ? raw.handle : null,
        error: typeof raw.error === "string" ? raw.error : null,
      };
      if (connectorsListeners.size === 0) pendingConnectorsChange = change;
      for (const listener of connectorsListeners) listener(change);
    });
    // A chart webview is a separate page that the web app cannot reach. The
    // web app posts its port here, and the main process checks the webview
    // and hands the port to it.
    window.addEventListener("message", (event) => {
      if (event.source !== window || event.origin !== window.location.origin || event.ports.length !== 1) return;
      const data = event.data as { type?: unknown; guestId?: unknown } | null;
      if (data?.type !== "skynet-usercontent-bridge" || typeof data.guestId !== "number") return;
      ipcRenderer.postMessage("usercontent:connect", { guestId: data.guestId }, [...event.ports]);
    });
    const onSignal = (channel: string) => (listener: () => void): (() => void) => {
      const handler = () => listener();
      ipcRenderer.on(channel, handler);
      return () => {
        ipcRenderer.removeListener(channel, handler);
      };
    };
    // The chat of this window, when it is a small window of one chat. The main process gives it.
    const popOutArg = process.argv.find((arg) => arg.startsWith("--skynet-pop-out="));
    const popOutChat = popOutArg ? decodeURIComponent(popOutArg.slice(popOutArg.indexOf("=") + 1)) : null;
    contextBridge.exposeInMainWorld("skynetDesktop", {
      usercontentWebview: true,
      // Two fingers go back and forward. Only a Mac tells a trackpad from a wheel that tilts.
      ...(process.platform === "darwin" && {
        trackpad: {
          onBegin: onSignal("trackpad-scroll:begin"),
          onEnd: onSignal("trackpad-scroll:end"),
          zoom: (): number => webFrame.getZoomFactor(),
        },
      }),
      popOut: {
        chat: popOutChat,
        state: (): Promise<string[] | null> => ipcRenderer.invoke("pop-out:state"),
        open: (chat: string): Promise<boolean> => ipcRenderer.invoke("pop-out:open", chat),
        close: (chat: string): Promise<void> => ipcRenderer.invoke("pop-out:close", chat),
        // Close the small window and show its chat in the main window.
        back: (chat: string): Promise<boolean> => ipcRenderer.invoke("pop-out:return", chat),
        // Open a page of the app in the main window.
        go: (path: string): Promise<boolean> => ipcRenderer.invoke("pop-out:go", path),
        onChanged: (listener: (chats: string[]) => void): (() => void) => {
          const handler = (_event: IpcRendererEvent, chats: string[]) => listener(chats);
          ipcRenderer.on("pop-out:changed", handler);
          return () => {
            ipcRenderer.removeListener("pop-out:changed", handler);
          };
        },
        onGo: (listener: (path: string) => void): (() => void) => {
          const handler = (_event: IpcRendererEvent, path: string) => listener(path);
          ipcRenderer.on("pop-out:go", handler);
          return () => {
            ipcRenderer.removeListener("pop-out:go", handler);
          };
        },
      },
      updateState: (): Promise<UpdateSnapshot | null> => ipcRenderer.invoke("updates:state"),
      checkForUpdate: (): Promise<void> => ipcRenderer.invoke("updates:check"),
      downloadUpdate: (): Promise<void> => ipcRenderer.invoke("updates:download"),
      installUpdate: (): Promise<void> => ipcRenderer.invoke("updates:install"),
      setUpdateChannel: (channel: UpdateChannel): Promise<void> => ipcRenderer.invoke("updates:set-channel", channel),
      onUpdateState: (listener: (update: UpdateSnapshot | null) => void): (() => void) => {
        const handler = (_event: IpcRendererEvent, update: UpdateSnapshot | null) => listener(update);
        ipcRenderer.on("updates:state", handler);
        return () => {
          ipcRenderer.removeListener("updates:state", handler);
        };
      },
      helpDetails: (): Promise<HelpDetails | null> => ipcRenderer.invoke("help:details"),
      cleanForHelp: (text: string): Promise<string | null> => ipcRenderer.invoke("help:clean", text),
      // `reader` tells who uses the path: the chat engine, which can run in WSL, or this computer.
      pickFolder: (start?: string, reader?: "engine" | "computer"): Promise<string | null> => ipcRenderer.invoke("folders:pick", start, reader),
      pickPath: (kind: "file" | "folder", reader?: "engine" | "computer"): Promise<string | null> => ipcRenderer.invoke("paths:pick", kind, reader),
      createFolder: (name: string, reader?: "engine" | "computer"): Promise<string | null> => ipcRenderer.invoke("folders:create", name, reader),
      signedOut: (): Promise<void> => ipcRenderer.invoke("account:signed-out"),
      clisOnHost: (): Promise<string[]> => ipcRenderer.invoke("clis:on-host"),
      lowPower: (): Promise<boolean | null> => ipcRenderer.invoke("power:low"),
      openFile: (folder: string, file: string, reveal: boolean): Promise<boolean> =>
        ipcRenderer.invoke("files:open", folder, file, reveal),
      copyFile: (folder: string, file: string): Promise<boolean> => ipcRenderer.invoke("files:copy", folder, file),
      copyReceivedFile: (name: string, bytes: Uint8Array): Promise<boolean> =>
        ipcRenderer.invoke("files:copy-received", name, bytes),
      revealFolder: (folder: string): Promise<boolean> => ipcRenderer.invoke("folders:reveal", folder),
      listEditors: (): Promise<{ editors: { id: string; label: string }[]; chosen: string | null }> => ipcRenderer.invoke("editors:list"),
      openInEditor: (folder: string, file: string | null, line: number | null, editor: string | null): Promise<boolean> =>
        ipcRenderer.invoke("editors:open", folder, file, line, editor),
      chooseEditor: (editor: string): Promise<boolean> => ipcRenderer.invoke("editors:choose", editor),
      // The main window owns the badge, the agent's browser, the screen pictures and the user's interface.
      ...(popOutChat === null && {
        setBadgeCount: (count: number): Promise<void> => ipcRenderer.invoke("badge:set", count),
      }),
      // The Linux app inside WSL: a picture on the clipboard of Windows never comes with the paste itself.
      ...(process.platform === "linux" && (process.env["WSL_DISTRO_NAME"] || process.env["WSL_INTEROP"]) && {
        takeWslImagePaste: (): Promise<Uint8Array | null> => ipcRenderer.invoke("clipboard:wsl-image"),
      }),
      // It only names the path. The folder still needs a pick before an agent or an action may use it.
      pathForFile: async (file: File): Promise<string | null> => {
        const name = webUtils.getPathForFile(file);
        return name ? ipcRenderer.invoke("paths:for-engine", name) : null;
      },
      onConnectorsChanged: (listener: (change: ConnectorsChange) => void): (() => void) => {
        connectorsListeners.add(listener);
        // A result from before the page subscribed (a cold start) goes to the first listener.
        if (pendingConnectorsChange) {
          const change = pendingConnectorsChange;
          pendingConnectorsChange = null;
          queueMicrotask(() => listener(change));
        }
        return () => {
          connectorsListeners.delete(listener);
        };
      },
      // The app's own choices: the quit keys, the questions before a delete or a close, the menu bar and the badge.
      // Each window shows the hint of its own quit keys.
      behaviour: {
        get: (): Promise<unknown> => ipcRenderer.invoke("behaviour:get"),
        save: (change: unknown): Promise<unknown> => ipcRenderer.invoke("behaviour:save", change),
        onQuitHint: (listener: (hint: unknown) => void): (() => void) => {
          const handler = (_event: IpcRendererEvent, hint: unknown) => listener(hint);
          ipcRenderer.on("behaviour:quit-hint", handler);
          return () => {
            ipcRenderer.removeListener("behaviour:quit-hint", handler);
          };
        },
      },
      // The chat engine of this computer. `get` gives null when this app has none, and `set` restarts the app.
      engine: {
        get: (): Promise<unknown> => ipcRenderer.invoke("engine-switch:get"),
        set: (on: boolean): Promise<unknown> => ipcRenderer.invoke("engine-switch:set", on),
      },
      ...(popOutChat === null && {
        // The user's own interface. This page answers its requests, because only this page has the sign-in.
        customInterface: {
          state: (): Promise<unknown> => ipcRenderer.invoke("interface:state"),
          use: (source: string): Promise<unknown> => ipcRenderer.invoke("interface:use", source),
          retry: (): Promise<unknown> => ipcRenderer.invoke("interface:retry"),
          restore: (): Promise<unknown> => ipcRenderer.invoke("interface:restore"),
          onChanged: (listener: (state: unknown) => void): (() => void) => {
            const handler = (_event: IpcRendererEvent, state: unknown) => listener(state);
            ipcRenderer.on("interface:changed", handler);
            return () => {
              ipcRenderer.removeListener("interface:changed", handler);
            };
          },
          relay: (listener: (ask: unknown) => void): (() => void) => {
            const handler = (_event: IpcRendererEvent, ask: unknown) => listener(ask);
            ipcRenderer.on("interface:ask", handler);
            ipcRenderer.send("interface:relay", true);
            return () => {
              ipcRenderer.removeListener("interface:ask", handler);
              ipcRenderer.send("interface:relay", false);
            };
          },
          answer: (answer: unknown): void => ipcRenderer.send("interface:answer", answer),
        },
      // The switch that keeps the chats at work after the app closes.
      backgroundService: {
        state: (): Promise<unknown> => ipcRenderer.invoke("background-service:state"),
        act: (action: string): Promise<unknown> => ipcRenderer.invoke("background-service:act", action),
      },
      // The switch that runs the chat engine only in WSL. Windows only.
      wslEngine: {
        state: (): Promise<unknown> => ipcRenderer.invoke("wsl-engine:state"),
        set: (change: { wslOnly?: boolean; distro?: string | null }): Promise<unknown> => ipcRenderer.invoke("wsl-engine:set", change),
      },
      // The agent's browser: the main process owns its pages, the web app shows
        // the active one in its Browser tab at the bounds it sends.
        browser: {
          state: (): Promise<unknown> => ipcRenderer.invoke("browser:state"),
          command: (command: { type: string; url?: string; tabId?: string }): Promise<{ ok?: true; error?: string }> =>
            ipcRenderer.invoke("browser:command", command),
          setDefaults: (defaults: unknown): Promise<void> => ipcRenderer.invoke("browser:defaults", defaults),
          setTexts: (texts: unknown): Promise<void> => ipcRenderer.invoke("browser:texts", texts),
          setKeys: (keys: unknown): Promise<void> => ipcRenderer.invoke("browser:keys", keys),
          clearProfile: (id: string): Promise<void> => ipcRenderer.invoke("browser:clear-profile", id),
          pick: (): Promise<unknown> => ipcRenderer.invoke("browser:pick"),
          cancelPick: (): Promise<void> => ipcRenderer.invoke("browser:pick-cancel"),
          record: (options: { on: boolean; keys?: boolean; mouse?: boolean }): Promise<{ ok?: true; tabId?: string; error?: string }> => ipcRenderer.invoke("browser:record", options),
          onRecording: (listener: (event: unknown) => void): (() => void) => {
            const handler = (_event: IpcRendererEvent, event: unknown) => listener(event);
            ipcRenderer.on("browser:recording", handler);
            return () => {
              ipcRenderer.removeListener("browser:recording", handler);
            };
          },
          setBounds: (bounds: { x: number; y: number; width: number; height: number; mini?: boolean } | null): Promise<void> =>
            ipcRenderer.invoke("browser:bounds", bounds),
          // Cookie import (macOS). The site list carries no cookie values; the import needs its ticket.
          importInfo: (): Promise<unknown> => ipcRenderer.invoke("browser:import-info"),
          importSites: (source: string, texts: unknown): Promise<unknown> => ipcRenderer.invoke("browser:import-sites", { source, texts }),
          importRun: (ticket: string, sites: string[]): Promise<unknown> => ipcRenderer.invoke("browser:import-run", { ticket, sites }),
          importRemove: (sites: string[] | { sites: string[]; profile: string } | null): Promise<unknown> =>
            ipcRenderer.invoke("browser:import-remove", sites),
          importPrompt: (action: "snooze" | "dismiss"): Promise<unknown> => ipcRenderer.invoke("browser:import-prompt", action),
          clearData: (): Promise<unknown> => ipcRenderer.invoke("browser:clear-data"),
          openPrivacySettings: (): Promise<unknown> => ipcRenderer.invoke("browser:open-privacy-settings"),
          onChanged: (listener: (state: unknown) => void): (() => void) => {
            const handler = (_event: IpcRendererEvent, state: unknown) => listener(state);
            ipcRenderer.on("browser:changed", handler);
            return () => {
              ipcRenderer.removeListener("browser:changed", handler);
            };
          },
        },
      }),
      // Pictures of the screen for the message box (macOS, Windows and Wayland). The main process takes them and owns the shortcut.
      ...((process.platform === "darwin" || process.platform === "win32" || (process.platform === "linux" && isWayland())) && popOutChat === null && {
        capture: {
          state: (): Promise<unknown> => ipcRenderer.invoke("capture:state"),
          windows: (): Promise<unknown> => ipcRenderer.invoke("capture:windows"),
          take: (target: { kind: "window"; id: string } | { kind: "area" }): Promise<unknown> => ipcRenderer.invoke("capture:take", target),
          save: (change: unknown): Promise<unknown> => ipcRenderer.invoke("capture:save", change),
          // The shortcut works only while the page asks for it.
          listen: (on: boolean): Promise<void> => ipcRenderer.invoke("capture:listen", on),
          openPermission: (): Promise<void> => ipcRenderer.invoke("capture:open-permission"),
          openTextPermission: (): Promise<void> => ipcRenderer.invoke("capture:open-text-permission"),
          // Where the picture that waits on the screen goes in the page; null takes it away. Resolves when it is there.
          land: (place: { x: number; y: number; width: number; height: number } | null): Promise<void> => ipcRenderer.invoke("capture:land", place),
          // The step that a Linux desktop needs for a picture without its picker; null where there is none. An action does that step first.
          setup: (action?: "install" | "remove" | "enable" | "disable"): Promise<unknown> => ipcRenderer.invoke("capture:setup", action),
          // The shortcut of a Linux desktop, and the config file that holds it on niri and Hyprland; null on other systems.
          shortcut: (): Promise<unknown> => ipcRenderer.invoke("capture:shortcut"),
          retryShortcut: (): Promise<void> => ipcRenderer.invoke("capture:shortcut-retry"),
          // `choose` opens the file dialog of the system first. Null when the user closes it.
          previewShortcut: (request: { operation: "install" | "remove"; shortcut?: string; choose?: boolean }): Promise<unknown> =>
            ipcRenderer.invoke("capture:shortcut-preview", request),
          applyShortcut: (id: string): Promise<unknown> => ipcRenderer.invoke("capture:shortcut-apply", id),
          onShortcutChanged: (listener: () => void): (() => void) => {
            const handler = () => listener();
            ipcRenderer.on("capture:shortcut-changed", handler);
            return () => {
              ipcRenderer.removeListener("capture:shortcut-changed", handler);
            };
          },
          restart: (): Promise<void> => ipcRenderer.invoke("capture:restart"),
          onShot: (listener: (shot: unknown) => void): (() => void) => {
            const handler = (_event: IpcRendererEvent, shot: unknown) => listener(shot);
            ipcRenderer.on("capture:shot", handler);
            return () => {
              ipcRenderer.removeListener("capture:shot", handler);
            };
          },
        },
      }),
      // Computer use: the access cards and the "using" bar. The main process owns the grants.
      computer: {
        state: (): Promise<unknown> => ipcRenderer.invoke("computer:state"),
        respond: (id: string, allow: boolean): Promise<boolean> => ipcRenderer.invoke("computer:respond", { id, allow }),
        stop: (): Promise<boolean> => ipcRenderer.invoke("computer:stop"),
        // The user's next turn ends an old stop of the agent browser. The computer access does not change.
        turnStarted: (chat: string): Promise<unknown> => ipcRenderer.invoke("browser:turn-ended", chat),
        // The end of a turn also ends the user's stop of the agent browser, but not when the server never started
        // the turn: then the stopped turn can still run. An old web app does not send `started`.
        turnEnded: (chat: string, started?: boolean): Promise<boolean> => {
          if (started !== false) ipcRenderer.invoke("browser:turn-ended", chat).catch(() => {});
          return ipcRenderer.invoke("computer:turn-ended", chat);
        },
        chatEnded: (chat: string): Promise<boolean> => ipcRenderer.invoke("computer:chat-ended", chat),
        // Only a deleted chat closes its browser tabs. A chat that leaves the screen keeps them.
        chatDeleted: (chat: string): Promise<unknown> => ipcRenderer.invoke("browser:chat-deleted", chat),
        onChanged: (listener: (state: unknown) => void): (() => void) => {
          const handler = (_event: IpcRendererEvent, state: unknown) => listener(state);
          ipcRenderer.on("computer:changed", handler);
          return () => {
            ipcRenderer.removeListener("computer:changed", handler);
          };
        },
      },
    });
  }
  // The web app marks its dark theme with a "dark" class on <html>. The main
  // process picks the Dock icon and the window background from it.
  let sent: string | null = null;
  const report = () => {
    const theme = document.documentElement.classList.contains("dark") ? "dark" : "light";
    if (theme === sent) return;
    sent = theme;
    ipcRenderer.send("theme:changed", theme);
  };
  // The window has no native title bar on macOS. This mark tells the web app
  // to keep room for the traffic lights and to make its header a drag region.
  const markInset = (inset: boolean) => {
    if (inset) document.documentElement.dataset.desktopTitlebar = "inset";
    else delete document.documentElement.dataset.desktopTitlebar;
  };
  // On Windows and Linux the page gets the size of the window buttons from CSS env(titlebar-area-*), also in full screen, so its mark never changes.
  const overlay = process.platform === "win32" || process.platform === "linux";
  if (!overlay) ipcRenderer.on("titlebar:inset", (_event: IpcRendererEvent, inset: boolean) => markInset(inset));
  window.addEventListener("DOMContentLoaded", () => {
    if (process.platform === "darwin") markInset(true);
    if (overlay) document.documentElement.dataset.desktopTitlebar = "overlay";
    report();
    new MutationObserver(report).observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
  });
}
