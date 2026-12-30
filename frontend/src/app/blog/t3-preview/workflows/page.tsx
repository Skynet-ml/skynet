import { loadPreview } from "../load-texts";
import { WorkflowsPreview } from "./workflows-preview";

export default async function Page() {
  const { texts, now } = await loadPreview("workflows");
  return <WorkflowsPreview texts={texts} now={now} />;
}
