import * as React from "react";

type Take = (files: File[], text: string) => void;

// The side pane and the message box have no common owner that knows both, so the box on screen registers here.
let messageBox: Take | null = null;

/** The message box on screen takes the page parts that the user points at. Undefined: this chat takes none. */
export function useBrowserPicks(take: Take | undefined): void {
  const latest = React.useRef(take);
  React.useLayoutEffect(() => {
    latest.current = take;
  });
  const on = take !== undefined;
  React.useEffect(() => {
    if (!on) return;
    const mine: Take = (files, text) => latest.current?.(files, text);
    messageBox = mine;
    return () => {
      if (messageBox === mine) messageBox = null;
    };
  }, [on]);
}

/** Adds a picked part of a page to the message on screen. False when no message box takes it. */
export function addBrowserPick(files: File[], text: string): boolean {
  messageBox?.(files, text);
  return messageBox !== null;
}

/** The picture that the desktop app sends for a picked part, as a file for the message. */
export function pictureFile(base64: string, name: string): File {
  const bytes = Uint8Array.from(atob(base64), (char) => char.charCodeAt(0));
  return new File([bytes], name, { type: "image/png" });
}
