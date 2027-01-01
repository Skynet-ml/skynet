/** The one step in Settings that lets a Linux desktop take the window in front without its picker. */
import { changeGnome, gnomeState, type GnomeStatus } from "./capture-linux-gnome-setup";
import { changeHelper, type HelperKind, type HelperPaths, helperState, type SetupStatus } from "./capture-linux-helper";
import { niriSocket } from "./capture-linux-niri";
import { linuxBackend } from "./capture-linux-session";
import { BusConnection, onDesktop } from "./linux-session";

export interface CaptureSetup {
  kind: "gnome" | HelperKind;
  status: GnomeStatus | SetupStatus;
  detail?: string;
}

async function helperSetup(kind: HelperKind, paths: HelperPaths, action: unknown): Promise<CaptureSetup> {
  if (action === "install" || action === "remove") await changeHelper(kind, paths, action);
  return { kind, status: (await helperState(kind, paths)).status };
}

/** Do the step that the user chose, if any, and say what is left. Null where the desktop needs nothing of Skynet. */
export async function captureSetup(appId: string, paths: HelperPaths, action?: unknown): Promise<CaptureSetup | null> {
  if (onDesktop("hyprland")) return helperSetup("hyprland", paths, action);
  const gnome = onDesktop("gnome");
  if (niriSocket() || (!gnome && !onDesktop("kde"))) return null;
  const connection = new BusConnection();
  try {
    const { backend } = await linuxBackend(connection, appId);
    if (backend === "portal") return null;
    if (!gnome) return backend === "kde" ? await helperSetup("kde", paths, action) : null;
    if (action === "install" || action === "enable" || action === "disable") await changeGnome(connection, paths, action);
    return { kind: "gnome", ...(await gnomeState(connection, paths)) };
  } finally {
    connection.close();
  }
}
