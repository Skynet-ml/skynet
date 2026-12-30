import { readFile } from "node:fs/promises";
import path from "node:path";
import { connection } from "next/server";
import { notFound } from "next/navigation";
import type { Texts } from "@/features/pull-requests";
import { PullRequestsPreview } from "./pull-requests-preview";

// Sample data only. The product never links here, and the whole folder goes away at the join.
export default async function Page() {
  if (process.env.NODE_ENV === "production") notFound();
  await connection();
  const now = await Promise.resolve().then(Date.now);
  const file = path.join(process.cwd(), "../.engine-i18n/pull-requests.json");
  const texts = JSON.parse(await readFile(file, "utf8")) as Texts;
  return <PullRequestsPreview texts={texts} now={now} />;
}
