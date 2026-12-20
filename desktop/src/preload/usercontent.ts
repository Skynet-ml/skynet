import { ipcRenderer, type IpcRendererEvent } from "electron";

// The chart webview's preload. The main process sets it; the page cannot pick
// another. It hands the app's port to the host page as a message from the
// page's own window and origin, which is the only connect the page accepts
// when it has no parent.
ipcRenderer.on("usercontent:port", (event: IpcRendererEvent) => {
  window.postMessage({ type: "skynet-usercontent-connect" }, window.location.origin, event.ports);
});
