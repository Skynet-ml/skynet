"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { msg } from "@/shared/lib/messages";
import {
  captureBridge,
  receiveShots,
  useSnapState,
  type SnapShot,
} from "./bridge";
import { SnapShotDialog } from "./components/SnapShotDialog";
import { SnapShotItem } from "./components/SnapShotItem";
import { landPicture } from "./land";
import { answerSnapRequests } from "./request";
import { playSnapSound } from "./sound";
import { rememberSource } from "./sources";
import type { SnapSource, SnapTarget } from "./types";

/**
 * The screen capture of one composer: the row for its add menu and the window choice.
 *
 * `onPicture` puts the picture in the draft on screen; undefined when that chat takes no pictures.
 * Both nodes are null where the feature does not exist.
 */
export function useSnapShot(onPicture: ((files: File[]) => void) | undefined): {
  item: React.ReactNode;
  dialog: React.ReactNode;
} {
  const state = useSnapState();
  const active = state !== null && onPicture !== undefined;
  const [open, setOpen] = React.useState(false);
  const [source, setSource] = React.useState<SnapSource>({ status: "loading" });
  // An answer that comes after a newer question, or after the dialog closed, does not count.
  const question = React.useRef(0);

  const failed = () => toast.error(msg("snap_shot.failed"));

  const close = () => {
    question.current += 1;
    setOpen(false);
  };

  const readWindows = async () => {
    const id = ++question.current;
    try {
      const next = await captureBridge()!.windows();
      if (id === question.current) setSource(next);
    } catch {
      if (id !== question.current) return;
      close();
      failed();
    }
  };

  const show = () => {
    setSource({ status: "loading" });
    setOpen(true);
    void readWindows();
  };

  const receive = (shot: SnapShot) => {
    switch (shot.status) {
      case "taken": {
        close();
        playSnapSound(state?.settings.sound ?? "off");
        if (shot.source) rememberSource(shot.name, shot.source);
        const add = () => onPicture?.([new File([shot.bytes], shot.name, { type: shot.type })]);
        // The picture on the screen goes away by itself when nothing answers.
        if (shot.flies) void landPicture(add).catch(() => {});
        else add();
        return;
      }
      case "no-permission":
      case "needs-restart":
        question.current += 1;
        setSource({ status: shot.status });
        setOpen(true);
        return;
      case "failed":
        failed();
        return;
      case "needs-setup":
        toast.error(msg("snap_shot.setup_needed"));
        return;
      case "shortcut-failed":
        toast.error(msg("snap_shot.shortcut_lost"));
        return;
      case "cancelled":
    }
  };

  const take = async (target: SnapTarget) => {
    // It goes away while the user selects an area, so it is not in that picture.
    close();
    try {
      receive(await captureBridge()!.take(target));
    } catch {
      failed();
    }
  };

  const onShot = React.useEffectEvent(receive);
  React.useEffect(() => (active ? receiveShots((shot) => onShot(shot)) : undefined), [active]);

  const onRequest = React.useEffectEvent(show);
  React.useEffect(() => (active ? answerSnapRequests(() => onRequest()) : undefined), [active]);

  // The user comes back from System Settings.
  const blocked = open && (source.status === "no-permission" || source.status === "needs-restart");
  const onFocus = React.useEffectEvent(readWindows);
  React.useEffect(() => {
    if (!blocked) return;
    const listener = () => void onFocus();
    window.addEventListener("focus", listener);
    return () => window.removeEventListener("focus", listener);
  }, [blocked]);

  if (!active) return { item: null, dialog: null };
  const { enabled, shortcut } = state.settings;
  return {
    // A Linux desktop can give other keys than the ones of the settings.
    item: <SnapShotItem key="snap-shot" shortcut={enabled && !state.keys ? shortcut : undefined} onOpen={show} />,
    dialog: (
      <SnapShotDialog
        open={open}
        source={source}
        area={state.area ?? true}
        onOpenChange={(next) => (next ? show() : close())}
        onCapture={(target) => void take(target)}
        onOpenPermission={() => void captureBridge()?.openPermission().catch(failed)}
        onRestart={() => void captureBridge()?.restart().catch(failed)}
      />
    ),
  };
}
