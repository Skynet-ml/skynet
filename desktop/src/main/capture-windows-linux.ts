import { desktopCapturer } from "electron";

const SIZE = { width: 2_560, height: 1_600 };

/**
 * The pictures of a Wayland session.
 *
 * An app cannot see the windows of other apps there. Electron asks the
 * desktop, which shows its own window picker and gives only what the user
 * chose. Each question shows the picker again, so the chosen picture stays
 * here until the web app takes it.
 */
export class PortalPicker {
  private chosen = new Map<string, Buffer>();

  /** Ask the desktop for a window. The list is empty when the user closes the picker. */
  async previews(): Promise<Array<{ id: string; name: string; preview: string | null }>> {
    const sources = await desktopCapturer.getSources({ types: ["window"], thumbnailSize: SIZE });
    const usable = sources.filter(({ thumbnail }) => !thumbnail.isEmpty());
    this.chosen = new Map(usable.map(({ id, thumbnail }) => [id.split(":")[1] ?? "", thumbnail.toPNG()]));
    return usable.map(({ id, name, thumbnail }) => ({
      id,
      // A desktop can keep the title to itself.
      name: name.trim() || "Window",
      preview: thumbnail.resize({ width: 480 }).toDataURL(),
    }));
  }

  /** The picture that the user chose in `previews`. */
  async captureWindow(id: number): Promise<Buffer> {
    const png = this.chosen.get(String(id));
    if (!png) throw new Error("the window is gone");
    return png;
  }

  /** The shortcut: the user chooses a window or a screen in the picker. Null when the user closes it. */
  async captureFront(): Promise<Buffer | null> {
    const [source] = await desktopCapturer.getSources({ types: ["window", "screen"], thumbnailSize: SIZE });
    return source && !source.thumbnail.isEmpty() ? source.thumbnail.toPNG() : null;
  }
}

/** Two Shift keys are no shortcut for a Wayland desktop. */
export async function watchBothShifts(): Promise<never> {
  throw new Error("Wayland has no shortcut of two Shift keys");
}

export async function listScreenWindows(): Promise<never> {
  throw new Error("Wayland does not list the windows of other apps");
}
