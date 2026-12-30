import { loadPreview } from "../load-texts";
import { DiagnosticsPreview } from "./diagnostics-preview";

// Sample data only. The product never links here, and the whole folder goes away at the join.
export default async function Page() {
  const { texts, now } = await loadPreview("diagnostics");
  return <DiagnosticsPreview texts={texts} now={now} />;
}
