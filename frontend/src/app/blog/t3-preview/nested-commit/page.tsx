import { loadPreview } from "../load-texts";
import { NestedCommitPreview } from "./nested-commit-preview";

// Sample data only. The product never links here, and the whole folder goes away at the join.
export default async function Page() {
  const { texts } = await loadPreview("nested-commit");
  return <NestedCommitPreview texts={texts} />;
}
