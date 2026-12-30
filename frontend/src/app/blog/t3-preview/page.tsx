import { readFile } from "node:fs/promises";
import path from "node:path";
import { connection } from "next/server";
import { notFound } from "next/navigation";
import type { Texts } from "@/features/organise-chats";
import { OrganiseChatsPreview } from "./organise-chats-preview";

// Sample data only. The product never links here, and the whole folder goes away at the join.
export default async function Page() {
  if (process.env.NODE_ENV === "production") notFound();
  await connection();
  // The page is built for each request, so the sample times are always near the real time.
  const now = await Promise.resolve().then(Date.now);
  const file = path.join(process.cwd(), "../.engine-i18n/organise-chats.json");
  const texts = JSON.parse(await readFile(file, "utf8")) as Texts;
  return <OrganiseChatsPreview texts={texts} now={now} />;
}
