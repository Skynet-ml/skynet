import * as React from "react";

type AddFiles = (files: File[]) => void;

// The side pane and the message box have no common owner that knows both, so the box on screen registers here.
let messageBox: AddFiles | null = null;

/** The message box on screen takes the pictures of devices. Undefined: this chat takes none. */
export function useDevicePictures(addFiles: AddFiles | undefined): void {
  React.useEffect(() => {
    if (!addFiles) return;
    messageBox = addFiles;
    return () => {
      if (messageBox === addFiles) messageBox = null;
    };
  }, [addFiles]);
}

/** Adds a picture to the message on screen. False when no message box takes it. */
export function addDevicePicture(file: File): boolean {
  messageBox?.([file]);
  return messageBox !== null;
}
