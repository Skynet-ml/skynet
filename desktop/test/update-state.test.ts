import { describe, expect, it } from "vitest";
import { firstSnapshot, nextSnapshot, releaseNotes, type UpdateEvent, type UpdateSnapshot } from "../src/main/update-state";

const play = (...events: UpdateEvent[]): UpdateSnapshot => events.reduce(nextSnapshot, firstSnapshot("1.0.0"));
const check: UpdateEvent = { type: "check" };
const found: UpdateEvent = { type: "found", at: 5, version: "1.1.0", notes: ["New"] };
const ready: UpdateEvent[] = [check, found, { type: "download" }, { type: "downloaded" }];

describe("nextSnapshot", () => {
  it("goes from the check to the install", () => {
    expect(play(check).state.kind).toBe("checking");
    expect(play(check, { type: "none", at: 5 })).toMatchObject({ state: { kind: "current" }, checkedAt: 5 });
    expect(play(check, found)).toMatchObject({ state: { kind: "available", version: "1.1.0" }, checkedAt: 5, notes: ["New"] });
    expect(play(...ready).state).toEqual({ kind: "ready", version: "1.1.0" });
    expect(play(...ready, { type: "install" }).state).toEqual({ kind: "installing", version: "1.1.0" });
  });

  it("names the step that failed, and allows a new try", () => {
    expect(play(check, { type: "error" }).state).toEqual({ kind: "failed", version: null, step: "check" });
    const download = play(check, found, { type: "download" }, { type: "error" });
    expect(download.state).toEqual({ kind: "failed", version: "1.1.0", step: "download" });
    expect(nextSnapshot(download, { type: "download" }).state.kind).toBe("downloading");
    const install = play(...ready, { type: "install" }, { type: "error" });
    expect(install.state).toEqual({ kind: "failed", version: "1.1.0", step: "install" });
    expect(nextSnapshot(install, { type: "install" }).state.kind).toBe("installing");
  });

  it("a later check or error does not take a ready update away", () => {
    const snapshot = play(...ready);
    expect(nextSnapshot(snapshot, check)).toBe(snapshot);
    expect(nextSnapshot(snapshot, { type: "error" })).toBe(snapshot);
  });

  it("a new check keeps the offer, as T3 Code does, until it finds something else", () => {
    const offer = play(check, found);
    expect(nextSnapshot(offer, check)).toBe(offer);
    expect(nextSnapshot(offer, { type: "error" })).toBe(offer);
    expect(nextSnapshot(offer, { ...found, version: "1.2.0" } as UpdateEvent).state).toEqual({ kind: "available", version: "1.2.0" });
    expect(nextSnapshot(offer, { type: "none", at: 9 })).toMatchObject({ state: { kind: "current" }, checkedAt: 9, notes: [] });
  });

  it("does not download or install before there is an update", () => {
    const snapshot = play();
    expect(nextSnapshot(snapshot, { type: "download" })).toBe(snapshot);
    expect(nextSnapshot(snapshot, { type: "install" })).toBe(snapshot);
  });
});

describe("releaseNotes", () => {
  it("keeps only the lines that say what changed", () => {
    const raw = "## What's Changed\n- **Faster** start by [Sam](https://example.com/sam)\n* Tables &amp; lists\n\n## New Contributors\n- somebody";
    expect(releaseNotes(raw)).toEqual(["Faster start by Sam", "Tables & lists"]);
  });

  it("reads HTML notes", () => {
    expect(releaseNotes("<h2>1.1.0</h2><ul><li>One</li><li>Two</li></ul>")).toEqual(["One", "Two"]);
  });

  it("cuts long lines and long lists, and is empty without notes", () => {
    expect(releaseNotes("x".repeat(400))[0]).toHaveLength(220);
    expect(releaseNotes(Array(20).fill("- a").join("\n"))).toHaveLength(8);
    expect(releaseNotes(undefined)).toEqual([]);
  });
});
