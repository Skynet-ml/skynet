import { readFile } from "node:fs/promises";
import path from "node:path";
import { connection } from "next/server";
import { notFound } from "next/navigation";
import type { ScreenTexts } from "@/shared/lib/screen-texts";

/** The texts of `.engine-i18n/<name>.json`, and the time, for one preview page. */
export async function loadPreview(...names: string[]) {
  if (process.env.NODE_ENV === "production") notFound();
  await connection();
  const now = await Promise.resolve().then(Date.now);
  const files = await Promise.all(
    names.map((name) => readFile(path.join(process.cwd(), `../.engine-i18n/${name}.json`), "utf8")),
  );
  const texts = Object.assign({}, ...files.map((file) => JSON.parse(file))) as ScreenTexts;
  return { texts, now };
}
