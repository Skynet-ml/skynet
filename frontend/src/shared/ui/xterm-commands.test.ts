import { test } from "node:test";
import assert from "node:assert/strict";
import {
  type CommandTerm,
  MARK_OSC,
  RAIL_LINES,
  parseMark,
  trackCommands,
} from "./xterm-commands.ts";

const NONCE = "a".repeat(32);
const OTHER = "b".repeat(32);

/** A fake terminal: a cursor and the markers and rails the tracker asks for. */
function fakeTerm() {
  const handlers = new Map<number, (data: string) => boolean>();
  const rails: { line: number; disposed: boolean }[] = [];
  const buffer = { baseY: 0, cursorY: 0 };
  const term: CommandTerm = {
    parser: {
      registerOscHandler(ident, callback) {
        handlers.set(ident, callback);
        return { dispose: () => handlers.delete(ident) };
      },
    },
    registerMarker(offset = 0) {
      const marker = {
        line: buffer.baseY + buffer.cursorY + offset,
        isDisposed: false,
        dispose() {},
      };
      marker.dispose = () => {
        marker.isDisposed = true;
      };
      return marker;
    },
    registerDecoration({ marker }) {
      const rail = { line: marker.line, disposed: false };
      rails.push(rail);
      return {
        onRender: () => undefined,
        dispose: () => {
          rail.disposed = true;
        },
      };
    },
    buffer: {
      active: {
        get baseY() {
          return buffer.baseY;
        },
        get cursorY() {
          return buffer.cursorY;
        },
      },
    },
  };
  const osc = (ident: number, data: string) => handlers.get(ident)?.(data);
  return { term, osc, rails, buffer, handlers };
}

test("parseMark reads start and prompt marks and refuses others", () => {
  assert.deepEqual(parseMark(`${NONCE};C`), { nonce: NONCE, kind: "C" });
  assert.deepEqual(parseMark(`${NONCE};P;-1`), { nonce: NONCE, kind: "P", exit: -1 });
  assert.equal(parseMark(`${NONCE};X`), null);
  assert.equal(parseMark("short;C"), null);
});

test("a failed command gets a rail on each output line; a passed one gets none", () => {
  const { term, osc, buffer, rails } = fakeTerm();
  trackCommands(term);
  buffer.cursorY = 1;
  osc(MARK_OSC, `${NONCE};C`);
  buffer.cursorY = 4;
  osc(MARK_OSC, `${NONCE};P;2`);
  assert.deepEqual(
    rails.map((r) => r.line),
    [1, 2, 3],
  );
  osc(MARK_OSC, `${NONCE};C`);
  buffer.cursorY = 6;
  osc(MARK_OSC, `${NONCE};P;0`);
  // Enter on an empty line shows a prompt again, with the last exit code and no command.
  osc(MARK_OSC, `${NONCE};P;2`);
  assert.equal(rails.length, 3);
});

test("a long failed output gets a rail on its last lines only", () => {
  const { term, osc, buffer, rails } = fakeTerm();
  trackCommands(term);
  osc(MARK_OSC, `${NONCE};C`);
  buffer.cursorY = RAIL_LINES + 50;
  osc(MARK_OSC, `${NONCE};P;1`);
  assert.equal(rails.length, RAIL_LINES);
  assert.equal(rails[0]?.line, 50);
});

test("a mark with another nonce does not count", () => {
  const { term, osc, buffer, rails } = fakeTerm();
  trackCommands(term);
  osc(MARK_OSC, `${NONCE};P;0`);
  osc(MARK_OSC, `${OTHER};C`);
  buffer.cursorY = 2;
  osc(MARK_OSC, `${NONCE};P;1`);
  assert.equal(rails.length, 0);
  osc(MARK_OSC, `${NONCE};C`);
  buffer.cursorY = 4;
  osc(MARK_OSC, `${OTHER};P;1`);
  assert.equal(rails.length, 0);
});

test("reset forgets the nonce and the rails; dispose drops the handler", () => {
  const { term, osc, buffer, rails, handlers } = fakeTerm();
  const tracker = trackCommands(term);
  osc(MARK_OSC, `${NONCE};C`);
  buffer.cursorY = 2;
  osc(MARK_OSC, `${NONCE};P;1`);
  assert.equal(rails.length, 2);
  tracker.reset();
  assert.ok(rails.every((r) => r.disposed));
  osc(MARK_OSC, `${OTHER};C`);
  buffer.cursorY = 3;
  osc(MARK_OSC, `${OTHER};P;1`);
  assert.equal(rails.length, 3);
  tracker.dispose();
  assert.equal(handlers.size, 0);
});
