import { execFile } from "node:child_process";
import type { WebContents } from "electron";

/** WSLg hands a Windows screenshot to Chromium as text or as a BMP, never as a file. This reads only the picture, as T3 Code does. */
const READ_IMAGE = `
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$image = [System.Windows.Forms.Clipboard]::GetImage()
if ($null -eq $image) { exit 0 }
$png = [System.IO.MemoryStream]::new()
$image.Save($png, [System.Drawing.Imaging.ImageFormat]::Png)
$png.WriteTo([Console]::OpenStandardOutput())
`;
const PRESS_MS = 1000;

/** PowerShell of Windows, which WSL puts on the PATH. Tests pass a fake. */
export type ReadClipboard = () => Promise<Uint8Array | null>;

const readWindowsClipboard: ReadClipboard = () =>
  new Promise((resolve) => {
    execFile(
      "powershell.exe",
      ["-NoProfile", "-NonInteractive", "-STA", "-Command", READ_IMAGE],
      { encoding: "buffer", timeout: 5000, maxBuffer: 50 * 1024 * 1024 },
      (error, png) => resolve(!error && png.length > 0 ? png : null),
    );
  });

const presses = new WeakMap<WebContents, number>();
const reading = new WeakSet<WebContents>();

/** Remember the paste key of the user, so that a page cannot read the clipboard of Windows by itself. */
export function trackWslImagePaste(contents: WebContents): void {
  contents.on("before-input-event", (_event, input) => {
    if (input.type !== "keyDown") return;
    const isPaste = input.control && !input.alt && !input.meta && !input.shift && !input.isAutoRepeat && (input.code === "KeyV" || input.key.toLowerCase() === "v");
    if (isPaste) presses.set(contents, performance.now());
    else presses.delete(contents);
  });
  contents.on("blur", () => presses.delete(contents));
}

/** The picture on the clipboard of Windows as a PNG, one time for each press of the paste key. */
export async function takeWslImagePaste(contents: WebContents, read: ReadClipboard = readWindowsClipboard): Promise<Uint8Array | null> {
  const pressed = presses.get(contents);
  presses.delete(contents);
  if (pressed === undefined || performance.now() - pressed > PRESS_MS || reading.has(contents)) return null;
  reading.add(contents);
  try {
    const png = await read();
    return contents.isFocused() ? png : null;
  } finally {
    reading.delete(contents);
  }
}
