import { contextBridge, ipcRenderer, type IpcRendererEvent } from "electron";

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
    type UpdateStatus = "none" | "downloading" | "ready" | "installing";
    type UpdateProgress = { received: number; total: number | null; secondsLeft: number | null };
    type PowerState = { keepAwake: boolean; login: { supported: boolean; on: boolean; blocked: boolean } };
    // A chart webview is a separate page that the web app cannot reach. The
    // web app posts its port here, and the main process checks the webview
    // and hands the port to it.
    window.addEventListener("message", (event) => {
      if (event.source !== window || event.origin !== window.location.origin || event.ports.length !== 1) return;
      const data = event.data as { type?: unknown; guestId?: unknown } | null;
      if (data?.type !== "skynet-usercontent-bridge" || typeof data.guestId !== "number") return;
      ipcRenderer.postMessage("usercontent:connect", { guestId: data.guestId }, [...event.ports]);
    });
    contextBridge.exposeInMainWorld("skynetDesktop", {
      usercontentWebview: true,
      updateStatus: (): Promise<UpdateStatus> => ipcRenderer.invoke("updates:status"),
      installUpdate: (): Promise<void> => ipcRenderer.invoke("updates:install"),
      onUpdateStatus: (listener: (status: UpdateStatus) => void): (() => void) => {
        const handler = (_event: IpcRendererEvent, status: UpdateStatus) => listener(status);
        ipcRenderer.on("updates:status", handler);
        return () => {
          ipcRenderer.removeListener("updates:status", handler);
        };
      },
      updateProgress: (): Promise<UpdateProgress | null> => ipcRenderer.invoke("updates:progress"),
      onUpdateProgress: (listener: (progress: UpdateProgress | null) => void): (() => void) => {
        const handler = (_event: IpcRendererEvent, progress: UpdateProgress | null) => listener(progress);
        ipcRenderer.on("updates:progress", handler);
        return () => {
          ipcRenderer.removeListener("updates:progress", handler);
        };
      },
      pickFolder: (): Promise<string | null> => ipcRenderer.invoke("folders:pick"),
      pickPath: (kind: "file" | "folder"): Promise<string | null> => ipcRenderer.invoke("paths:pick", kind),
      createFolder: (name: string): Promise<string | null> => ipcRenderer.invoke("folders:create", name),
      signedOut: (): Promise<void> => ipcRenderer.invoke("account:signed-out"),
      clisOnHost: (): Promise<string[]> => ipcRenderer.invoke("clis:on-host"),
      openFile: (folder: string, file: string, reveal: boolean): Promise<boolean> =>
        ipcRenderer.invoke("files:open", folder, file, reveal),
      copyFile: (folder: string, file: string): Promise<boolean> => ipcRenderer.invoke("files:copy", folder, file),
      copyReceivedFile: (name: string, bytes: Uint8Array): Promise<boolean> =>
        ipcRenderer.invoke("files:copy-received", name, bytes),
      revealFolder: (folder: string): Promise<boolean> => ipcRenderer.invoke("folders:reveal", folder),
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
      // Phone control. Linux is not supported, so its page shows no settings for it. `confirm` gets only the id
      // of a change: the main process reads the change itself and asks the person in a native dialog.
      phoneControl:
        process.platform === "darwin" || process.platform === "win32"
          ? {
              confirm: (changeId: string): Promise<string> => ipcRenderer.invoke("remote:confirm", changeId),
              // Opens the approval page in the browser. False when it did not open.
              approve: (): Promise<boolean> => ipcRenderer.invoke("remote:approve"),
              power: (): Promise<PowerState | null> => ipcRenderer.invoke("remote:power"),
              // The main process keeps the computer awake only while a chat works.
              setWorking: (chat: string, working: boolean): Promise<void> => ipcRenderer.invoke("remote:turn", chat, working),
              setKeepAwake: (on: boolean): Promise<PowerState | null> => ipcRenderer.invoke("remote:keep-awake", on),
              setStartAtLogin: (on: boolean): Promise<PowerState | null> => ipcRenderer.invoke("remote:start-at-login", on),
            }
          : undefined,
      // The agent's browser: the main process owns its pages, the web app shows
      // the active one in its Browser tab at the bounds it sends.
      browser: {
        state: (): Promise<unknown> => ipcRenderer.invoke("browser:state"),
        command: (command: { type: string; url?: string; tabId?: string }): Promise<{ ok?: true; error?: string }> =>
          ipcRenderer.invoke("browser:command", command),
        setBounds: (bounds: { x: number; y: number; width: number; height: number } | null): Promise<void> =>
          ipcRenderer.invoke("browser:bounds", bounds),
        // Cookie import (macOS). The site list carries no cookie values; the import needs its ticket.
        importInfo: (): Promise<unknown> => ipcRenderer.invoke("browser:import-info"),
        importSites: (source: string, texts: unknown): Promise<unknown> => ipcRenderer.invoke("browser:import-sites", { source, texts }),
        importRun: (ticket: string, sites: string[]): Promise<unknown> => ipcRenderer.invoke("browser:import-run", { ticket, sites }),
        importRemove: (sites: string[] | null): Promise<unknown> => ipcRenderer.invoke("browser:import-remove", sites),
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
  // On Windows the page gets the size of the window buttons from CSS env(titlebar-area-*), also in full screen, so its mark never changes.
  const windows = process.platform === "win32";
  if (!windows) ipcRenderer.on("titlebar:inset", (_event: IpcRendererEvent, inset: boolean) => markInset(inset));
  window.addEventListener("DOMContentLoaded", () => {
    if (process.platform === "darwin") markInset(true);
    if (windows) document.documentElement.dataset.desktopTitlebar = "overlay";
    report();
    new MutationObserver(report).observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
  });
}
