/** Require the exact typed confirmation before the account is deleted. */
export function accountDeletionConfirmed(confirmation: string): boolean {
  return confirmation === "DELETE";
}
