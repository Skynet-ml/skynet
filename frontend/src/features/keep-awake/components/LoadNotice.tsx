"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { KeepAwakeApi } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";

import { useWindowActivity } from "../hooks/use-window-activity";

const CHECK_MS = 30_000;

type Freeze = Awaited<ReturnType<KeepAwakeApi["lastFreeze"]>>;
const read = () => engineCall<Freeze>("keepAwake", "lastFreeze");

/** Says once for each stop that the engine could not answer for some time, and why when the computer says it. */
export function LoadNotice() {
  const { shown, data } = useEngineRead(read, CHECK_MS);
  useWindowActivity(shown);
  // An older stop of the engine is not news when the app opens.
  const [opened] = React.useState(() => Date.now());
  const told = React.useRef(opened);
  React.useEffect(() => {
    if (!data || Date.parse(data.at) <= told.current) return;
    told.current = Date.parse(data.at);
    toast.warn(
      data.load === null
        ? msg("keep_awake.freeze", { seconds: data.seconds })
        : msg("keep_awake.freeze_load", {
            seconds: data.seconds,
            load: data.load,
            cores: data.cores,
          }),
      { toastId: "engine-freeze" },
    );
  }, [data]);
  return null;
}
