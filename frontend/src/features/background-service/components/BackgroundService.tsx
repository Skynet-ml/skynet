"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "react-toastify";

import { readOpenChats } from "@/features/app-update";
import { msg } from "@/shared/lib/messages";
import { serviceBridge } from "../bridge";
import type { ServiceAction, ServiceState } from "../types";
import { BackgroundServiceRow } from "./BackgroundServiceRow";

const CHATS_CHANGED = "skynet:conversations-changed";
/** Working chats change often, so many changes together cost one read. */
const CHATS_WAIT_MS = 500;

/** The row of the installed app. No row on the web, and none where the app cannot have a service. */
export function BackgroundService() {
  const [service, setService] = useState<ServiceState | null>(null);
  const [busy, setBusy] = useState<ServiceAction | null>(null);
  const [workingChats, setWorkingChats] = useState(0);

  const load = useCallback(async () => {
    const bridge = serviceBridge();
    if (!bridge) return;
    const read = await bridge.state().catch(() => null);
    setService(read ?? { status: "failed" });
  }, []);
  useEffect(() => void load(), [load]);

  const running = service?.status === "running";
  useEffect(() => {
    if (!running) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const read = () =>
      void readOpenChats().then((chats) => {
        // Chats that cannot be read keep the last number.
        if (live && chats) setWorkingChats(chats.filter(({ state }) => state === "works").length);
      });
    const later = () => {
      clearTimeout(timer);
      timer = setTimeout(read, CHATS_WAIT_MS);
    };
    read();
    window.addEventListener(CHATS_CHANGED, later);
    return () => {
      live = false;
      clearTimeout(timer);
      window.removeEventListener(CHATS_CHANGED, later);
    };
  }, [running]);

  if (!service || service.status === "unavailable") return null;

  const act = async (action: ServiceAction) => {
    setBusy(action);
    try {
      const next = await serviceBridge()?.act(action);
      if (!next) throw new Error("The app refused the action.");
      setService(next);
    } catch {
      toast.error(msg("settings.upkeep.save_failed"));
      await load();
    } finally {
      setBusy(null);
    }
  };
  return (
    <BackgroundServiceRow
      service={service}
      busy={busy}
      workingChats={workingChats}
      onAction={(action) => void act(action)}
      onRetry={() => {
        setService({ status: "loading" });
        void load();
      }}
    />
  );
}
