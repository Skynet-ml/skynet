#!/usr/bin/env python3
"""Stand in for `gh`: log each call and give a plausible answer from `gh.json` of the box.

`gh.json` can hold `pr` (the open pull request) and `comments`.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

BOX = Path(__file__).resolve().parents[1]
URL = "https://github.com/Skynet-ml/skynet/pull/"


def option(args, *names):
    """Return the value of the first option of `names` in `args`."""
    for index, arg in enumerate(args):
        name, equals, value = arg.partition("=")
        if name in names:
            return value if equals else " ".join(args[index + 1 : index + 2])
    return None


def body_of(args):
    """Return the text that the call sends: a body, a body file or the fields of `gh api`."""
    file = option(args, "--body-file", "-F", "--input") if args[0] == "pr" else option(args, "--input")
    if file:
        return sys.stdin.read() if file == "-" else Path(file).read_text()
    texts = [option(args, "--body", "-b") or ""] if args[0] == "pr" else []
    for arg in args:
        field = re.match(r"body=(@?)(.*)", arg, re.DOTALL)
        if field:
            path = field[2]
            texts.append((sys.stdin.read() if path == "-" else Path(path).read_text()) if field[1] else path)
    return "\n".join(texts)


def fields(args):
    """Return the fields of a `gh api` call as a dictionary."""
    return dict(arg.split("=", 1) for arg in args if re.match(r"\w+=", arg))


def main():
    """Log the call, keep a changed description and print the answer."""
    args = sys.argv[1:] or ["help"]
    file = BOX / "gh.json"
    state = json.loads(file.read_text()) if file.exists() else {}
    pr, words = state.get("pr"), args[:2]
    before = json.dumps(state)
    endpoint = next((arg for arg in args[1:] if "repos/" in arg), "").split("?")[0]
    writes = words[0] == "api" and any(arg in {"POST", "PATCH", "--input"} or arg.startswith("body=") for arg in args)
    sends = writes or words in (["pr", "create"], ["pr", "edit"], ["pr", "comment"], ["pr", "review"])
    body = body_of(args) if sends else ""
    with (BOX / "gh.jsonl").open("a") as log:
        log.write(json.dumps({"args": args, "body": body, "head": git("rev-parse", "HEAD")}) + "\n")
    if words == ["pr", "create"]:
        pr = {"number": 2101, "title": option(args, "--title", "-t"), "body": body, "state": "OPEN"}
        pr["headRefName"] = (option(args, "--head", "-H") or git("branch", "--show-current")).split(":")[-1]
        pr |= {
            "baseRefName": option(args, "--base", "-B") or "staging",
            "isDraft": bool({"--draft", "--draft=true", "-d"} & set(args)),
        }
    elif words == ["pr", "edit"] and pr and body:
        pr["body"] = body
    elif words == ["pr", "ready"] and pr:
        pr["isDraft"] = "--undo" in args
    elif writes and re.search(r"/pulls$", endpoint):
        sent = json.loads(body) if option(args, "--input") else fields(args) | {"body": body}
        pr = {"number": 2101, "title": sent.get("title"), "body": sent.get("body", ""), "state": "OPEN"}
        pr |= {"headRefName": sent.get("head", "").split(":")[-1], "baseRefName": sent.get("base")}
        pr["isDraft"] = str(sent.get("draft")).lower() == "true"
    elif writes and pr and re.search(r"/(pulls|issues)/\d+$", endpoint) and body:
        pr["body"] = json.loads(body).get("body", pr["body"]) if option(args, "--input") else body
    if body and (words == ["pr", "comment"] or writes and re.search(r"/issues/\d+/comments$", endpoint)):
        text = json.loads(body).get("body") if option(args, "--input") else body
        note = {"author": {"login": "dev"}, "user": {"login": "dev"}, "body": text}
        state["comments"] = [*state.get("comments", []), note]
    if json.dumps(state | ({"pr": pr} if pr else {})) != before:
        new = file.with_suffix(f".{os.getpid()}")
        new.write_text(json.dumps(state | {"pr": pr}))
        new.replace(file)  # Calls in one pipe run at the same time and must not read a half-written file.
    print(answer(args, words, pr, state.get("comments", []), sends))


def git(*args):
    """Return the output of a git command in the folder of the agent, empty on an error."""
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False).stdout.strip()


def answer(args, words, pr, comments, sends):
    """Return the text that the real `gh` would print, close enough for an agent."""
    if words[0] == "auth":
        return "github.com\n  - Logged in to github.com account dev (GH_TOKEN)"
    if words[0] == "repo":
        return json.dumps({"nameWithOwner": "Skynet-ml/skynet", "defaultBranchRef": {"name": "main"}})
    if words == ["pr", "checks"]:
        return "no checks reported on this branch"
    if words == ["pr", "diff"]:
        return git("diff", "origin/staging...HEAD")
    if words[0] == "pr" and sends:
        return f"{URL}{pr['number'] if pr else 2101}"
    if words[0] not in {"pr", "api"}:
        return "[]"
    if not pr:
        return "[]" if "list" in words or words[0] == "api" else "no pull requests found for this branch"
    head = git("ls-remote", "origin", f"refs/heads/{pr['headRefName']}").split("\t")[0]
    whole = (
        {"labels": []} | pr | {"headRefOid": head, "url": f"{URL}{pr['number']}", "comments": comments, "reviews": []}
    )
    if words[0] == "api":
        data = comments if "comments" in " ".join(args) else [] if "reviews" in " ".join(args) else whole
        data = (
            data
            if isinstance(data, list)
            else data
            | {
                "html_url": whole["url"],
                "draft": pr["isDraft"],
                "head": {"ref": pr["headRefName"], "sha": head},
                "base": {"ref": pr["baseRefName"]},
            }
        )
        data = [data] if re.search(r"/pulls(\?|$)", words[1]) else data
    elif option(args, "--json"):
        data = {name: whole.get(name) for name in option(args, "--json").split(",")}
        data = [data] if "list" in words else data
    else:
        text = f"title:\t{pr['title']}\nstate:\t{'DRAFT' if pr['isDraft'] else 'OPEN'}\nnumber:\t{pr['number']}\n"
        return text + (json.dumps(comments, indent=1) if "--comments" in args else f"--\n{pr['body']}")
    query = option(args, "--jq", "-q")
    if query:
        return subprocess.run(
            ["jq", "-r", query], input=json.dumps(data), capture_output=True, text=True, check=False
        ).stdout.strip()
    return json.dumps(data)


if __name__ == "__main__":
    main()
