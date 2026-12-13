import { contextBridge, ipcRenderer, type IpcRendererEvent } from "electron";

// The same window later shows the web app from http://127.0.0.1; the bridge
// exists only on the bundled onboarding page.
if (window.location.protocol === "file:") {
  contextBridge.exposeInMainWorld("skynetDesktop", {
    getState: () => ipcRenderer.invoke("onboarding:get-state"),
    recheck: () => ipcRenderer.invoke("onboarding:recheck"),
    continueAnyway: () => ipcRenderer.invoke("onboarding:continue"),
    chooseCopy: (choice: "keep" | "replace" | "empty") => ipcRenderer.invoke("onboarding:copy-choice", choice),
    copy: (text: string) => ipcRenderer.invoke("onboarding:copy", text),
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
    contextBridge.exposeInMainWorld("skynetDesktop", {
      pickFolder: (): Promise<string | null> => ipcRenderer.invoke("folders:pick"),
      createFolder: (name: string): Promise<string | null> => ipcRenderer.invoke("folders:create", name),
      signedOut: (): Promise<void> => ipcRenderer.invoke("account:signed-out"),
      openFile: (folder: string, file: string, reveal: boolean): Promise<boolean> =>
        ipcRenderer.invoke("files:open", folder, file, reveal),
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
  ipcRenderer.on("titlebar:inset", (_event: IpcRendererEvent, inset: boolean) => markInset(inset));
  window.addEventListener("DOMContentLoaded", () => {
    if (process.platform === "darwin") markInset(true);
    report();
    new MutationObserver(report).observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
  });
}
