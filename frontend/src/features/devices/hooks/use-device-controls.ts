import * as React from "react";

import { engineCall, openEngineSession } from "@/features/local-engine";
import type {
  DeviceAction,
  DeviceDetail,
  DeviceElement,
  DeviceEvent,
  DeviceFold,
  DeviceTarget,
} from "@/features/local-engine/types";
import { useTabActive } from "@/shared/hooks/use-tab-active";

import { deviceActionFailed } from "./use-devices";

const ELEMENTS_EVERY_MS = 2_000;
const LOG_LENGTH = 100;

/** One text for one device, so an effect runs again only for another device. */
const keyOf = (target: DeviceTarget | null) => (target ? JSON.stringify(target) : null);

export interface DeviceControls {
  /** Null until the device answered. */
  detail: DeviceDetail | null;
  /** The device did not tell its settings. */
  failed: boolean;
  /** No control works while this is true. */
  busy: boolean;
  /** Resolves to false when the device refused it. */
  act: (action: DeviceAction) => Promise<boolean>;
  reload: () => void;
}

/** The settings of one device, and one change of them at a time. `target` is null while nothing shows them. */
export function useDeviceControls(target: DeviceTarget | null): DeviceControls {
  const key = keyOf(target);
  const [answer, setAnswer] = React.useState<{ key: string; detail: DeviceDetail | null } | null>(null);
  const [acting, setActing] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);
  const now = React.useRef(key);
  React.useEffect(() => {
    now.current = key;
  });

  React.useEffect(() => {
    if (key === null) return;
    let gone = false;
    engineCall<DeviceDetail>("deviceTools", "detail", JSON.parse(key)).then(
      (detail) => !gone && setAnswer({ key, detail }),
      () => !gone && setAnswer({ key, detail: null }),
    );
    return () => {
      gone = true;
    };
  }, [key, attempt]);

  const current = answer !== null && answer.key === key ? answer : null;
  const act = async (action: DeviceAction) => {
    if (key === null || acting) return false;
    setActing(true);
    try {
      const detail = await engineCall<DeviceDetail>("deviceTools", "act", JSON.parse(key), action);
      if (now.current === key) setAnswer({ key, detail });
      return true;
    } catch {
      deviceActionFailed();
      return false;
    } finally {
      setActing(false);
    }
  };
  return {
    detail: current?.detail ?? null,
    failed: current !== null && current.detail === null,
    busy: acting || !current?.detail,
    act,
    reload: () => {
      setAnswer(null);
      setAttempt((count) => count + 1);
    },
  };
}

/** The named things on the screen, read again and again. A failed read keeps the last ones. */
export function useDeviceElements(target: DeviceTarget | null): readonly DeviceElement[] {
  const watched = useTabActive();
  const key = keyOf(target);
  const [found, setFound] = React.useState<{ key: string; elements: readonly DeviceElement[] } | null>(null);
  React.useEffect(() => {
    if (key === null || !watched) return;
    let gone = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const read = async () => {
      try {
        const elements = await engineCall<DeviceElement[]>("deviceTools", "elements", JSON.parse(key));
        if (!gone) setFound({ key, elements });
      } catch {
        // The next read can work.
      }
      if (!gone) timer = setTimeout(() => void read(), ELEMENTS_EVERY_MS);
    };
    void read();
    return () => {
      gone = true;
      clearTimeout(timer);
    };
  }, [key, watched]);
  return found !== null && found.key === key ? found.elements : [];
}

/** How a phone is folded, and null for a phone that does not fold. It is read again when the picture gets another shape. */
export function useDeviceFold(
  target: DeviceTarget | null,
  ratio: number,
): { fold: DeviceFold | null; folding: boolean; setClosed: (closed: boolean) => void } {
  const key = keyOf(target);
  const [answer, setAnswer] = React.useState<{ key: string; fold: DeviceFold | null } | null>(null);
  const [folding, setFolding] = React.useState(false);
  const now = React.useRef(key);
  React.useEffect(() => {
    now.current = key;
  });
  React.useEffect(() => {
    if (key === null) return;
    let gone = false;
    engineCall<DeviceFold | null>("deviceTools", "fold", JSON.parse(key)).then(
      (fold) => !gone && setAnswer({ key, fold }),
      () => {},
    );
    return () => {
      gone = true;
    };
  }, [key, ratio]);
  const setClosed = async (closed: boolean) => {
    if (key === null || folding) return;
    setFolding(true);
    try {
      const fold = await engineCall<DeviceFold>("deviceTools", "setFold", JSON.parse(key), closed);
      if (now.current === key) setAnswer({ key, fold });
    } catch {
      deviceActionFailed();
    } finally {
      setFolding(false);
    }
  };
  return {
    fold: answer !== null && answer.key === key ? answer.fold : null,
    folding,
    setClosed: (closed) => void setClosed(closed),
  };
}

type LogEntry = Extract<DeviceEvent, { type: "log" }>["entries"][number];

/** The newest log lines of an iPhone simulator, and its app in front. It listens only while `target` is not null. */
export function useDeviceLog(target: DeviceTarget | null): {
  entries: readonly LogEntry[];
  /** Undefined until the device told it. */
  appId: string | null | undefined;
} {
  const key = keyOf(target);
  const [seen, setSeen] = React.useState<{ key: string; entries: readonly LogEntry[]; appId?: string | null } | null>(
    null,
  );
  React.useEffect(() => {
    if (key === null) return;
    const session = openEngineSession<DeviceEvent>("deviceTools", "openEvents", [JSON.parse(key)], (event) => {
      if (event.type !== "value") return;
      const value = event.value;
      setSeen((old) => {
        const last = old?.key === key ? old : { key, entries: [] };
        if (value.type === "app") return { ...last, appId: value.appId };
        const before = value.reset ? [] : last.entries;
        return { ...last, entries: [...before, ...value.entries].slice(-LOG_LENGTH) };
      });
    });
    return () => session.detach();
  }, [key]);
  const current = seen !== null && seen.key === key ? seen : null;
  return { entries: current?.entries ?? [], appId: current?.appId };
}
