import assert from "node:assert/strict";
import { test } from "node:test";
import { allowSound, openAudio } from "./engine-audio.ts";

const played: string[] = [];
class FakeAudio {
  static all: FakeAudio[] = [];
  src = "";
  ended = false;
  currentTime = 0;
  playbackRate = 1;
  defaultPlaybackRate = 1;
  error = new Error("bad sound");
  buffered = { length: 1, start: () => 0, end: () => 5 };
  onended: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor() {
    FakeAudio.all.push(this);
  }
  play = async () => void played.push(this.src);
  pause = () => {};
  load = () => {};
  removeAttribute = () => void (this.src = "");
}
class FakeSource extends EventTarget {
  static isTypeSupported = () => true;
  static last: FakeSource;
  readyState = "closed";
  appended: number[] = [];
  buffer = Object.assign(new EventTarget(), {
    updating: false,
    appendBuffer: (bytes: Uint8Array) => {
      assert.equal(this.buffer.updating, false);
      this.buffer.updating = true;
      this.appended.push(...bytes);
    },
  });
  constructor() {
    super();
    FakeSource.last = this;
  }
  addSourceBuffer = () => this.buffer;
  endOfStream = () => void (this.readyState = "ended");
  open = () => {
    this.readyState = "open";
    this.dispatchEvent(new Event("sourceopen"));
  };
  done = () => {
    this.buffer.updating = false;
    this.buffer.dispatchEvent(new Event("updateend"));
  };
}
const revoked: string[] = [];
let count = 0;
Object.assign(globalThis, { Audio: FakeAudio, MediaSource: FakeSource });
URL.createObjectURL = () => `blob:${(count += 1)}`;
URL.revokeObjectURL = (url) => void revoked.push(url);

test("the parts go to the player one at a time, then the stream ends", async () => {
  allowSound();
  const sound = openAudio();
  assert.equal(FakeAudio.all.length, 1, "the element of the click plays the reply");
  assert.match(played[0]!, /^data:audio\/wav/);
  sound.push(new Uint8Array([1]));
  sound.push(new Uint8Array([2]));
  const source = FakeSource.last;
  source.open();
  assert.deepEqual(source.appended, [1]);
  sound.end();
  source.done();
  assert.deepEqual(source.appended, [1, 2]);
  source.done();
  assert.equal(source.readyState, "ended");
  assert.equal(sound.seek(9), false);
  assert.equal(sound.seek(3), true);
  const [element] = FakeAudio.all;
  let over = false;
  void sound.finished.then(() => (over = true));
  // The end of the silence of the click is not the end of the reply.
  element!.onended!();
  await Promise.resolve();
  assert.equal(over, false);
  element!.ended = true;
  element!.onended!();
  await sound.finished;
  sound.close();
  assert.deepEqual(revoked, ["blob:1"]);
  element!.ended = false;
});

test("a player without streams waits for the whole sound", async () => {
  FakeSource.isTypeSupported = () => false;
  const sound = openAudio();
  sound.rate(1.5);
  played.length = 0;
  const playing = sound.play();
  sound.push(new Uint8Array([1]));
  await Promise.resolve();
  assert.deepEqual(played, []);
  sound.end();
  await playing;
  assert.deepEqual(played, ["blob:2"]);
  assert.equal(FakeAudio.all[0]!.playbackRate, 1.5);
  FakeAudio.all[0]!.onerror!();
  await assert.rejects(sound.finished, /bad sound/);
  sound.close();
});
