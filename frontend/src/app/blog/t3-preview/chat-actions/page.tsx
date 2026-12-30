import { loadPreview } from "../load-texts";
import { ChatActionsPreview } from "./chat-actions-preview";

// Sample data only. The product never links here, and the whole folder goes away at the join.
export default async function Page() {
  const { texts } = await loadPreview(
    "open-in-editor",
    "pop-out",
    "prompt-links",
    "ask-for-help",
    "snap-shot",
    "read-aloud",
  );
  return <ChatActionsPreview texts={texts} />;
}
