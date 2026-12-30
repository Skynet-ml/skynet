import { loadPreview } from "../load-texts";
import { McpScopePreview } from "./mcp-scope-preview";

// Sample data only. The product never links here, and the whole folder goes away at the join.
export default async function Page() {
  const { texts } = await loadPreview("mcp-scope");
  return <McpScopePreview texts={texts} />;
}
