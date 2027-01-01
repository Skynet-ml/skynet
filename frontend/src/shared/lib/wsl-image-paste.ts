type Desktop = { takeWslImagePaste?: () => Promise<Uint8Array | null> };

/**
 * The picture of a paste that has nothing else, in the Linux app inside WSL. Null for each other paste.
 * The app reads it from the clipboard of Windows, because the paste event never holds it there.
 */
export function wslImageOf(data: Pick<DataTransfer, "files" | "types" | "getData"> | null): Promise<File | null> | null {
  const take = (window as { skynetDesktop?: Desktop }).skynetDesktop?.takeWslImagePaste;
  if (!take || !data || data.files.length || data.getData("text/plain")) return null;
  if (![...data.types].every((type) => type === "text/plain")) return null;
  return take().then(
    (png) => png && new File([Uint8Array.from(png)], "image.png", { type: "image/png" }),
    () => null,
  );
}
