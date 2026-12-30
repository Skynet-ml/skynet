import { loadPreview } from "../load-texts";
import { IssuesPreview } from "./issues-preview";

// Sample data only. The product never links here, and the whole folder goes away at the join.
export default async function Page() {
  return <IssuesPreview {...await loadPreview("issues")} />;
}
