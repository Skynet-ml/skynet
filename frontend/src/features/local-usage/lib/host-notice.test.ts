import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { hideWarning, shownWarnings, type HostWarning } from "./host-notice.ts";

const disk: HostWarning = { kind: "disk", since: 100, bytes: 1 };
const memory: HostWarning = { kind: "memory", since: 200, bytes: 2 };
const now = new Date(2026, 5, 10, 22, 30).getTime();
const HOUR = 60 * 60 * 1000;

void describe("the hidden host warnings", () => {
  void it("hides one problem until it ends, and shows it when it comes back", () => {
    const hidden = hideWarning([], disk, "clear", now);
    assert.deepEqual(shownWarnings([disk, memory], hidden, now + 100 * HOUR), [memory]);
    const back = { ...disk, since: 300 };
    assert.deepEqual(shownWarnings([back], hidden, now), [back]);
  });

  void it("hides for one hour, also when the problem comes back in that hour", () => {
    const hidden = hideWarning([], disk, "hour", now);
    assert.deepEqual(shownWarnings([{ ...disk, since: 300 }], hidden, now + HOUR - 1), []);
    assert.deepEqual(shownWarnings([disk], hidden, now + HOUR), [disk]);
  });

  void it("hides until 9:00 of the next day", () => {
    const [item] = hideWarning([], disk, "tomorrow", now);
    assert.equal(item!.until, new Date(2026, 5, 11, 9).getTime());
  });

  void it("keeps one hide for each problem and drops the hides that ended", () => {
    const old = hideWarning([], memory, "hour", now);
    assert.deepEqual(
      hideWarning(old, disk, "clear", now + 2 * HOUR).map((item) => item.kind),
      ["disk"],
    );
    assert.equal(hideWarning(old, memory, "clear", now).length, 1);
  });
});
