"use client";

import * as React from "react";
import { toast } from "react-toastify";

import {
  type AccountExportFormat,
  type AccountExportStatus,
  createAccountExportLink,
  getAccountExport,
  startAccountExport,
} from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";

const POLL_MS = 3000;
const FRAME_ID = "account-export-download";

/**
 * Open `url` in a hidden frame, so that the browser downloads it and continues it after a lost
 * connection. A frame also keeps the Mac app on its page.
 */
function downloadInFrame(url: string) {
  document.getElementById(FRAME_ID)?.remove();
  const frame = document.createElement("iframe");
  frame.id = FRAME_ID;
  frame.hidden = true;
  frame.src = url;
  document.body.appendChild(frame);
}

/** The caller's data export: its state, a start, and a download that also begins by itself after a build. */
export function useAccountExport(signedOut: boolean) {
  const [status, setStatus] = React.useState<AccountExportStatus | null>(null);
  const [busy, setBusy] = React.useState(false);
  // A build that the first read finds began at a time that this view does not know.
  const [started, setStarted] = React.useState(false);

  const download = React.useCallback(async () => {
    setBusy(true);
    try {
      downloadInFrame(await createAccountExportLink());
      toast.success(msg("settings.privacy.export.success"));
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.privacy.export.error")));
      // The file can be past its time, so show the state that the server has now.
      await getAccountExport().then(setStatus, () => undefined);
    } finally {
      setBusy(false);
    }
  }, []);

  const start = React.useCallback(async (format: AccountExportFormat) => {
    setBusy(true);
    try {
      const next = await startAccountExport(format);
      setStatus(next);
      setStarted(true);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.privacy.export.error")));
    } finally {
      setBusy(false);
    }
  }, []);

  React.useEffect(() => {
    if (signedOut) return;
    let open = true;
    // Without this read the row only offers a new export.
    void getAccountExport().then(
      (read) => open && setStatus((now) => now ?? read),
      () => undefined,
    );
    return () => {
      open = false;
    };
  }, [signedOut]);

  const building = status?.state === "building";
  React.useEffect(() => {
    if (!building) return;
    let timer: ReturnType<typeof setTimeout>;
    let open = true;
    const poll = async () => {
      // A failed read says nothing about the build, so the next one tries again.
      const read = await getAccountExport().catch(() => null);
      if (!open) return;
      if (read && read.state !== "building") {
        setStatus(read);
        if (read.state === "ready") void download();
        return;
      }
      timer = setTimeout(() => void poll(), POLL_MS);
    };
    timer = setTimeout(() => void poll(), POLL_MS);
    return () => {
      open = false;
      clearTimeout(timer);
    };
  }, [building, download]);

  return { status, busy, started, start, download };
}
