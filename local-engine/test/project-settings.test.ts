/** Changes of the settings that one project replaces, against a fake connection that answers late. */
import assert from "node:assert/strict";
import { setTimeout as wait } from "node:timers/promises";
import { test } from "node:test";
import { changeProjectSettings } from "../src/project-settings.ts";
import { WS_METHODS } from "../src/t3.ts";

type Connection = Parameters<typeof changeProjectSettings>[0];
type Overrides = Record<string, Record<string, unknown> | null>;

function fake() {
  const state = { overrides: {} as Overrides, refuse: 0 };
  const call = async (method: string, input: { patch?: { projectSettingsOverrides: Overrides } }) => {
    const answer = { projectSettingsOverrides: { ...state.overrides } };
    await wait(5);
    if (method === WS_METHODS.serverGetSettings) return answer;
    if (state.refuse > 0) {
      state.refuse--;
      throw new Error("refused");
    }
    state.overrides = { ...state.overrides, ...input.patch!.projectSettingsOverrides };
    return { projectSettingsOverrides: state.overrides };
  };
  return { state, connection: { call } as unknown as Connection };
}

test("two changes of one project at the same time both stay", async () => {
  const { state, connection } = fake();
  await Promise.all([
    changeProjectSettings(connection, "a", { pullRequestMergeMethod: "squash" }),
    changeProjectSettings(connection, "a", { disabledSkills: {} }),
    changeProjectSettings(connection, "b", { pullRequestMergeMethod: "merge" }),
  ]);
  assert.deepEqual(state.overrides, { a: { pullRequestMergeMethod: "squash", disabledSkills: {} }, b: { pullRequestMergeMethod: "merge" } });
});

test("a refused change does not stop the next one", async () => {
  const { state, connection } = fake();
  state.refuse = 1;
  const [first, second] = await Promise.allSettled([
    changeProjectSettings(connection, "a", { pullRequestMergeMethod: "squash" }),
    changeProjectSettings(connection, "a", { pullRequestMergeMethod: "rebase" }),
  ]);
  assert.equal(first.status, "rejected");
  assert.equal(second.status, "fulfilled");
  assert.deepEqual(state.overrides, { a: { pullRequestMergeMethod: "rebase" } });
});

test("a change that adds to a value sees the change before it", async () => {
  const { state, connection } = fake();
  const off = (name: string) => changeProjectSettings(connection, "a", (own) => ({ disabledSkills: { ...own.disabledSkills, [name]: true } }));
  await Promise.all([off("one"), off("two")]);
  assert.deepEqual(state.overrides, { a: { disabledSkills: { one: true, two: true } } });
});
