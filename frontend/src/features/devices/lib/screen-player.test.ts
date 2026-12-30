import assert from "node:assert/strict";
import { test } from "node:test";

import { createScreenPlayer, quarterTurns } from "./screen-player.ts";

const CONFIG = { type: "config", codec: "avc1.640028" } as const;
const frame = (key: boolean) => ({ type: "frame", key, timestamp: 0, data: btoa("x") }) as const;

class Decoder {
  static last: Decoder;
  state = "unconfigured";
  decodeQueueSize = 0;
  decoded: string[] = [];
  constructor() {
    Decoder.last = this;
  }
  configure() {
    this.state = "configured";
  }
  decode({ type }: { type: string }) {
    this.decoded.push(type);
  }
  close() {
    this.state = "closed";
  }
}

function player(withVideo = true) {
  Object.assign(globalThis, {
    VideoDecoder: withVideo ? Decoder : undefined,
    EncodedVideoChunk: class {
      type: string;
      constructor(init: { type: string }) {
        this.type = init.type;
      }
    },
  });
  const said: string[] = [];
  const own = createScreenPlayer({
    canvas: () => null,
    onRatio: () => {},
    onBehind: () => void said.push("behind"),
    onBroken: () => void said.push("broken"),
  });
  return { own, said };
}

test("a picture that is behind drops frames until the next full picture", () => {
  const { own, said } = player();
  own.play(CONFIG);
  own.play(frame(true));
  Decoder.last.decodeQueueSize = 9;
  own.play(frame(false));
  assert.deepEqual(said, ["behind"]);
  Decoder.last.decodeQueueSize = 0;
  own.play(frame(false));
  own.play(frame(true));
  own.play(frame(false));
  assert.deepEqual(Decoder.last.decoded, ["key", "key", "delta"]);
});

test("a browser without video decoding says so", () => {
  const { own, said } = player(false);
  own.play(CONFIG);
  assert.deepEqual(said, ["broken"]);
});

test("a closed player frees the decoder and ignores late frames", () => {
  const { own } = player();
  own.play(CONFIG);
  own.close();
  own.play(frame(true));
  assert.equal(Decoder.last.state, "closed");
  assert.deepEqual(Decoder.last.decoded, []);
});

test("only an upright picture is turned", () => {
  assert.equal(quarterTurns("landscape_left", 100, 200), 1);
  assert.equal(quarterTurns("landscape_right", 100, 200), 3);
  assert.equal(quarterTurns("portrait_upside_down", 100, 200), 2);
  assert.equal(quarterTurns("landscape_left", 200, 100), 0);
});
