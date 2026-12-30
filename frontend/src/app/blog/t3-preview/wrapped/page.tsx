import { loadPreview } from "../load-texts";
import { WrappedPreview } from "./wrapped-preview";

// Sample data only. The product never links here, and the whole folder goes away at the join.
export default async function Page() {
  const { texts } = await loadPreview("wrapped");
  return <WrappedPreview texts={texts} />;
}
