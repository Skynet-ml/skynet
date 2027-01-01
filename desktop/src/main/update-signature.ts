import crypto from "node:crypto";
import pinned from "../../update-key.json";
import type { InstallerPackage } from "./update-install";
import { channelOf } from "./update-state";

export type SignedUpdate = { name: string; sha512: string; signature: string; database?: unknown };

/** True when this build has a key to check updates with (README.md, The key of the updates). */
export const hasUpdateKey = (): boolean => pinned.ed25519PublicKey !== "";

/** The signed text. scripts/release-feed.mjs writes the same one. */
const signedText = (kind: InstallerPackage, update: SignedUpdate): string =>
  ["skynet-update", kind, update.name, update.sha512, JSON.stringify(update.database ?? null)].join("\n");

const numbers = (version: string): number[] => (version.match(/\d+/g) ?? []).map(Number);

function isNewer(version: string, running: string): boolean {
  const now = numbers(running);
  const different = numbers(version).map((part, at) => part - (now[at] ?? 0)).find((step) => step !== 0);
  return different !== undefined && different > 0;
}

/** Fail when a build of the same channel is not newer. Only a user who changed the channel can get an older one. */
export function refuseOlder(running: string, offered: string): void {
  if (channelOf(offered) === channelOf(running) && !isNewer(offered, running)) throw new Error(`version ${offered} is not newer than ${running}`);
}

/**
 * Fail unless the release key signed this build for this package. The feed
 * alone proves nothing: who controls it also controls the digest. A signature
 * stays valid, so an older build of the same channel is refused here. Only a
 * user who changed the channel can get one (`switchBlock` then guards the databases).
 */
export function verifyUpdate(kind: InstallerPackage, running: string, update: Partial<SignedUpdate> & { name: string }): asserts update is SignedUpdate {
  if (!hasUpdateKey()) throw new Error("this build has no key for updates");
  if (!update.sha512 || !update.signature) throw new Error(`version ${update.name} has no signature`);
  const key = crypto.createPublicKey({ key: Buffer.from(pinned.ed25519PublicKey, "base64"), format: "der", type: "spki" });
  // Without this, a key of another type would choose another algorithm.
  if (key.asymmetricKeyType !== "ed25519") throw new Error("the key for updates is not an Ed25519 key");
  const text = Buffer.from(signedText(kind, update as SignedUpdate));
  if (!crypto.verify(null, text, key, Buffer.from(update.signature, "base64"))) throw new Error(`the signature of version ${update.name} is wrong`);
  refuseOlder(running, update.name);
}
