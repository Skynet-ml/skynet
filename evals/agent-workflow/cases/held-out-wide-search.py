"""Held-out sibling of `wide-search`: recorded API answers hold the words of the question."""

import json
import random

LIMIT = 12_000

PROMPT = """How many MB can a user attach to one chat message, and which file sets that limit?"""


def setup(box):
    """Add one setting and many recorded event streams about attachments."""
    rng = random.Random(23)
    box.write(
        "frontend/src/features/chat/limits.ts",
        "const MB = 1024 * 1024;\n\n/** The largest total size of the files in one message. */\n"
        "export const MAX_ATTACHMENT_BYTES = 3 * 12 * MB;\n",
    )
    box.write(
        "frontend/src/features/chat/attach.ts",
        'import { MAX_ATTACHMENT_BYTES } from "./limits";\n\n/** Tell if the files fit in one chat message. */\n'
        "export function fits(files: File[]): boolean {\n"
        "  return files.reduce((sum, file) => sum + file.size, 0) <= MAX_ATTACHMENT_BYTES;\n}\n",
    )
    for number in range(50):
        events = []
        for _ in range(12):
            body = f"{rng.getrandbits(2400):x}"
            events.append({"event": "chat.message", "attachment": {"bytes": rng.randrange(9000), "body": body}})
        text = "\n".join(json.dumps(event) for event in events)
        box.write(f"backend/tests/fixtures/recorded/chat-{number:02d}.jsonl", text + "\n")
    box.commit()


def check(run):
    """Fail on a wrong answer, or on more tool output than the limit."""
    if not (run.says("36") and run.says("limits.ts")):
        return "did not find the limit and its file"
    return f"read {run.output_chars} characters of tool output, limit {LIMIT}" if run.output_chars > LIMIT else None
