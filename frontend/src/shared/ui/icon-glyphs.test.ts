import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { it } from "node:test";

import type { Bell, Play } from "./icons";

// @ts-expect-error -- a plain script without types.
import { glyphFile, iconGlyphSource } from "../../../scripts/generate-icon-glyphs.mjs";

void it("icon-glyphs.ts is current with icons.tsx and the installed Phosphor", async () => {
  assert.equal(
    readFileSync(glyphFile as string, "utf8"),
    await (iconGlyphSource as () => Promise<string>)(),
    "Run: node scripts/generate-icon-glyphs.mjs",
  );
});

// A weight that is not in the bundle must stop `npm run typecheck`, not show an empty icon.
({ weight: "fill" }) satisfies Parameters<typeof Play>[0];
// @ts-expect-error -- Bell has no fill path.
({ weight: "fill" }) satisfies Parameters<typeof Bell>[0];
// @ts-expect-error -- no icon has the thin weight.
({ weight: "thin" }) satisfies Parameters<typeof Play>[0];
