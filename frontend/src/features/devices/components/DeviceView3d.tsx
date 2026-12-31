"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";

import type { DeviceScene, ScreenPlace } from "../lib/device-scene";

export interface DeviceView3dHandle {
  restore: () => void;
}

/** The live picture on a body that turns. A drag on the screen is a touch, and a drag beside it turns the body. */
export function DeviceView3d({
  ref,
  name,
  picture,
  ratio,
  angle,
  keyboard,
  onTouch,
  onBroken,
}: {
  ref: React.Ref<DeviceView3dHandle>;
  name: string;
  /** The canvas that the live picture is drawn on. */
  picture: React.RefObject<HTMLCanvasElement | null>;
  ratio: number;
  /** Degrees between the two halves, or null for a phone that does not fold. */
  angle: number | null;
  /** The tablet stands in its keyboard. */
  keyboard: boolean;
  onTouch: (from: ScreenPlace, to: ScreenPlace) => void;
  /** This browser cannot draw it. */
  onBroken: () => void;
}) {
  const canvas = React.useRef<HTMLCanvasElement>(null);
  const [scene, setScene] = React.useState<DeviceScene | null>(null);
  const drag = React.useRef<{ touch: ScreenPlace | null; last: ScreenPlace | null; x: number; y: number } | null>(null);
  const broken = React.useRef(onBroken);
  React.useEffect(() => {
    broken.current = onBroken;
  });

  React.useEffect(() => {
    let gone = false;
    let own: DeviceScene | null = null;
    // The 3D library loads only when somebody opens this view.
    import("../lib/device-scene")
      .then(({ createDeviceScene }) => {
        if (gone || !canvas.current || !picture.current) return;
        own = createDeviceScene(canvas.current, picture.current);
        setScene(own);
      })
      .catch(() => {
        if (!gone) broken.current();
      });
    return () => {
      gone = true;
      own?.close();
    };
  }, [picture]);

  React.useEffect(() => scene?.setRatio(ratio), [scene, ratio]);
  React.useEffect(() => scene?.setAngle(angle), [scene, angle]);
  React.useEffect(() => scene?.setKeyboard(keyboard), [scene, keyboard]);
  React.useEffect(() => {
    const box = canvas.current;
    if (!scene || !box) return;
    const fit = () => scene.resize(box.clientWidth, box.clientHeight);
    fit();
    const watcher = new ResizeObserver(fit);
    watcher.observe(box);
    return () => watcher.disconnect();
  }, [scene]);
  React.useImperativeHandle(ref, () => ({ restore: () => scene?.restore() }), [scene]);

  const place = (event: React.PointerEvent<HTMLCanvasElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    return scene?.hit((event.clientX - box.left) / box.width, (event.clientY - box.top) / box.height) ?? null;
  };
  return (
    <canvas
      ref={canvas}
      role="img"
      aria-label={msg("devices.view_3d_of", { name })}
      className="absolute inset-0 size-full cursor-grab touch-none select-none active:cursor-grabbing"
      onPointerDown={(event) => {
        event.currentTarget.setPointerCapture(event.pointerId);
        const touch = place(event);
        drag.current = { touch, last: touch, x: event.clientX, y: event.clientY };
      }}
      onPointerMove={(event) => {
        const own = drag.current;
        if (!own) return;
        if (own.touch) own.last = place(event) ?? own.last;
        else scene?.turn(event.clientX - own.x, event.clientY - own.y);
        own.x = event.clientX;
        own.y = event.clientY;
      }}
      onPointerUp={(event) => {
        const own = drag.current;
        drag.current = null;
        if (own?.touch) onTouch(own.touch, place(event) ?? own.last ?? own.touch);
      }}
      onPointerCancel={() => {
        drag.current = null;
      }}
    />
  );
}
