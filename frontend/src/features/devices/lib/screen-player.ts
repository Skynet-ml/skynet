import type { DeviceOrientation, DeviceScreenEvent } from "@/features/local-engine/types";

/** More waiting frames than this, and the picture is too far behind the device. */
const LONGEST_QUEUE = 8;
const MOST_ERRORS = 3;

function bytes(base64: string): Uint8Array<ArrayBuffer> {
  const text = atob(base64);
  const data = new Uint8Array(text.length);
  for (let index = 0; index < text.length; index++) data[index] = text.charCodeAt(index);
  return data;
}

/** How far to turn the picture, in quarters of a circle. An Android picture turns by itself. */
export function quarterTurns(orientation: DeviceOrientation, width: number, height: number): number {
  if (width >= height) return 0;
  return { portrait: 0, landscape_left: 1, portrait_upside_down: 2, landscape_right: 3 }[orientation];
}

export interface ScreenPlayer {
  play(event: DeviceScreenEvent): void;
  close(): void;
}

/** Decodes the video of a device and draws it on the canvas that is there at that time. */
export function createScreenPlayer({
  canvas,
  onRatio,
  onBehind,
  onBroken,
}: {
  canvas: () => HTMLCanvasElement | null;
  /** Width over height, after the turn. */
  onRatio: (ratio: number) => void;
  /** Frames were dropped, so the device must send a full picture. */
  onBehind: () => void;
  /** This browser cannot show the video. */
  onBroken: () => void;
}): ScreenPlayer {
  let decoder: VideoDecoder | null = null;
  let config: VideoDecoderConfig | null = null;
  let orientation: DeviceOrientation = "portrait";
  let waitsForKey = true;
  let hasFrame = false;
  let errors = 0;
  let closed = false;

  const draw = (picture: CanvasImageSource, width: number, height: number) => {
    const target = canvas();
    const turns = quarterTurns(orientation, width, height);
    const sideways = turns % 2 === 1;
    const [shownWidth, shownHeight] = sideways ? [height, width] : [width, height];
    onRatio(shownWidth / shownHeight);
    const context = target?.getContext("2d");
    if (!target || !context) return;
    if (target.width !== shownWidth) target.width = shownWidth;
    if (target.height !== shownHeight) target.height = shownHeight;
    context.setTransform(1, 0, 0, 1, 0, 0);
    context.translate(shownWidth / 2, shownHeight / 2);
    context.rotate((turns * Math.PI) / 2);
    context.drawImage(picture, -width / 2, -height / 2, width, height);
  };

  const stop = () => {
    if (decoder && decoder.state !== "closed") decoder.close();
    decoder = null;
  };

  const open = () => {
    stop();
    waitsForKey = true;
    if (!config || closed) return;
    if (typeof VideoDecoder === "undefined") {
      onBroken();
      return;
    }
    const own = new VideoDecoder({
      output: (frame) => {
        if (!closed && decoder === own) {
          hasFrame = true;
          errors = 0;
          draw(frame, frame.displayWidth, frame.displayHeight);
        }
        frame.close();
      },
      error: () => {
        if (!closed && decoder === own) recover();
      },
    });
    decoder = own;
    try {
      own.configure(config);
    } catch {
      onBroken();
    }
  };

  const recover = () => {
    errors += 1;
    if (errors > MOST_ERRORS) {
      onBroken();
      return;
    }
    open();
    onBehind();
  };

  return {
    play(event) {
      if (closed) return;
      if (event.type === "config") {
        config = {
          codec: event.codec,
          optimizeForLatency: true,
          ...(event.description === undefined ? {} : { description: bytes(event.description) }),
        };
        open();
      } else if (event.type === "screen") {
        orientation = event.orientation;
      } else if (event.type === "image") {
        void createImageBitmap(new Blob([bytes(event.data)], { type: "image/jpeg" })).then(
          (picture) => {
            if (!closed && !hasFrame) draw(picture, picture.width, picture.height);
            picture.close();
          },
          // The video follows, so a bad first picture does not matter.
          () => {},
        );
      } else if (event.type === "frame") {
        if (decoder?.state !== "configured" || (waitsForKey && !event.key)) return;
        if (!event.key && decoder.decodeQueueSize > LONGEST_QUEUE) {
          waitsForKey = true;
          onBehind();
          return;
        }
        waitsForKey = false;
        try {
          decoder.decode(
            new EncodedVideoChunk({
              type: event.key ? "key" : "delta",
              timestamp: event.timestamp,
              data: bytes(event.data),
            }),
          );
        } catch {
          recover();
        }
      }
    },
    close() {
      closed = true;
      stop();
    },
  };
}
