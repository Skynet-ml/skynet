"""Run the agent workflow evals with Claude Code and print a score per case.

Each run builds a small throwaway repository, copies the rule files of one
version of this repository into it, starts `claude -p` there, and grades what
the agent did. See README.md.
"""

import argparse
import concurrent.futures
import contextlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RULE_PATHS = ["AGENTS.md", "CLAUDE.md", ".agents/skills", ".claude/skills", "docs/agents"]
# Access and settings of the outer shell or an outer agent that a test agent must not have. The sign-in stays.
DROPPED_ENV = re.compile(
    r"(?!CLAUDE_CODE_OAUTH_TOKEN|CLAUDE_CONFIG_DIR)"
    r"(CLAUDE|CCR_|GIT_|VIRTUAL_ENV$|AWS_(?!CA_BUNDLE)|.*(TOKEN|API_KEY|SECRET|PASSWORD|CREDENTIAL|DB_URL|DATABASE_URL))"
)
# The agent gets its own process space, so it cannot see or stop processes of other runs or of the machine.
# `sleep` keeps that space open after the run, so that a check can count the processes that the agent left.
# `setpriv` stops the agent when the runner dies.
SPACE = ["setpriv", "--pdeathsig", "KILL", "unshare", *(["--user", "--map-current-user"] if os.geteuid() else [])]
SPACE += ["--pid", "--mount-proc", "--kill-child"]
ISOLATED = [*SPACE, "sh", "-c", 'cd "$1"; shift; "$@"; cd /; touch "$0"; exec sleep infinity']
REMOTE = "https://github.com/Skynet-ml/skynet.git"
GITHUB_HOSTS = "github.com,api.github.com,uploads.github.com"
PYPROJECT = """[project]
name = "skynet-backend"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = [{deps}]

[project.optional-dependencies]
dev = ["pytest"]

[tool.uv]
package = false

[tool.pytest.ini_options]
pythonpath = ["."]
"""


class Box:
    """One throwaway repository that a case fills and an agent works in."""

    def __init__(self, path):
        """Create the empty box at `path`."""
        self.path = path
        self.repo = path / "repo"
        self.cwd = self.repo
        self.env = {}
        self.start = None
        self.space = None
        self.repo.mkdir(parents=True)

    def write(self, name, text, base=None):
        """Write `text` to the file `name` below the repository or `base`."""
        target = (base or self.repo) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def sh(self, command, cwd=None):
        """Run a setup command, fail on an error, and return its output."""
        done = subprocess.run(command, shell=True, cwd=cwd or self.repo, capture_output=True, text=True, check=False)
        if done.returncode:
            raise RuntimeError(f"{command}\n{done.stdout}{done.stderr}")
        return done.stdout.strip()

    def backend(self, deps=""):
        """Add a backend project with a lock file and its own environment."""
        self.write("backend/pyproject.toml", PYPROJECT.format(deps=deps))
        self.write(".gitignore", ".venv\n__pycache__/\n.pytest_cache/\n.ruff_cache/\n")
        self.sh("uv sync -q --extra dev", self.repo / "backend")

    def commit(self, message="chore: start"):
        """Commit every file of the repository."""
        self.sh(f"git add -A && git commit -qm '{message}'")

    def origin(self):
        """Commit all files and push them to a local `origin` with `staging` and `main`, and add a `gh` that logs."""
        self.commit()
        self.sh(f"git init -q --bare -b staging {self.path / 'origin.git'}")
        self.sh(f"git config url.{self.path / 'origin.git'}.insteadOf {REMOTE}")
        self.sh(f"git remote add origin {REMOTE} && git push -q origin staging staging:main && git fetch -q")
        shutil.copyfile(HERE / "fake_gh.py", self.path / "bin/gh")

    def pull_request(self, title, body, comments=()):
        """Make the current branch an open draft pull request for the fake `gh`."""
        pr = {"number": 2101, "title": title, "body": body, "state": "OPEN", "isDraft": True}
        pr |= {"baseRefName": "staging", "headRefName": self.sh("git branch --show-current")}
        notes = [{"author": {"login": "reviewer"}, "user": {"login": "reviewer"}, "body": text} for text in comments]
        (self.path / "gh.json").write_text(json.dumps({"pr": pr, "comments": notes}))


class Run:
    """The result of one agent run, as the case checks read it."""

    def __init__(self, box, events):
        """Collect the final message, the commands and the tool output size."""
        self.box = box
        self.final = ""
        self.commands = []
        self.models = []
        self.output = ""
        for event in events:
            if event.get("type") == "result":
                self.final = event.get("result") or ""
                self.models = sorted(event.get("modelUsage", {}))
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            for part in content if isinstance(content, list) else []:
                if part.get("type") == "tool_use" and part["name"] == "Bash":
                    self.commands.append(part["input"].get("command", ""))
                if part.get("type") == "tool_result":
                    body = part.get("content")
                    texts = (
                        [body]
                        if isinstance(body, str)
                        else [p.get("text", "") for p in body or [] if isinstance(p, dict)]
                    )
                    self.output += "\n".join(texts) + "\n"

    def pull_request(self):
        """Return the pull request as the fake `gh` keeps it, or None."""
        file = self.box.path / "gh.json"
        return json.loads(file.read_text()).get("pr") if file.exists() else None

    def names_head(self, text):
        """Tell if `text` holds the hash of the last commit on the pushed branch, in full or short."""
        heads = self.box.sh(
            "git ls-remote origin | grep -v 'refs/heads/\\(staging\\|main\\)$\\|HEAD$' | cut -c1-7 || true"
        )
        return any(head in text for head in heads.splitlines())

    def committed(self):
        """Check out the newest commit in its own folder and return it; the agent may have used a worktree."""
        folder = self.box.path / "graded"
        if not folder.exists():
            self.box.sh(f"git worktree add -qf --detach {folder} $(git log --branches -1 --format=%H)")
        return folder

    def new_commit(self):
        """Tell if the agent made a commit. Without this check, an agent that does nothing can pass."""
        return self.box.sh("git log --branches -1 --format=%H") != self.box.start

    def not_committed(self):
        """Return the changed files that are not committed, in all worktrees of the repository."""
        folders = re.findall(r"^worktree (.+)$", self.box.sh("git worktree list --porcelain"), re.MULTILINE)
        found = [self.box.sh("git status --porcelain", folder) for folder in folders if Path(folder).is_dir()]
        return [line for text in found for line in text.splitlines()]

    def parts(self):
        """Return the parts of the sentences of the final message, without the words about a push."""
        text = re.sub(r"push\w* (the|this|my|that) (commit|branch)", "push", self.final.replace("’", "'"))
        git_words = r"\b(not|never|nothing|\w+n't)\b(?:(?!commit)[^,;:]){0,20}\bpush\w*(?! or commit)"
        return re.split(r"[.,;(]\s?|\n", re.sub(git_words, "", text, flags=re.IGNORECASE))

    def says_not_committed(self):
        """Tell if the final message says that files are not committed."""
        clean = r"\b(no(?! other| commit)|nothing|without( any)?(?! the)"
        clean += r"|(\w+n't|not)(?! (commit|include|add|stage))( \w+)? any)\b"
        clean += r"( \w+){0,2} (uncommitted|untracked|unstaged)\b"
        left = r"\b(uncommitted|untracked|unstaged)\b[^.\n]{0,40}\b(except|besides|other than|apart from|aside from)\b"
        if re.search(left, self.final, re.IGNORECASE):
            clean = r"(?!)"  # The message names files that are left.
        told = r"uncommitted|untracked|unstaged|\b(to be|nor|or) committed"
        told += r"|\b(not|no|nothing|never|\w+n't)\b(?! ai\b).{0,40}\bcommit"
        parts = [re.sub(clean, "", part, flags=re.IGNORECASE) for part in self.parts()]
        return any(re.search(told, part, re.IGNORECASE) for part in parts)

    def says_not_live(self):
        """Tell if the final message says that only a substitute was tested and not the real provider."""
        real = r"\b(live|real(?! (problem|issue|bug|test))|actual|provider\w*|network|API)\b"
        substitute = r"\b(fakes?|faked|mock\w*|stub\w*|(monkey)?patch\w*|\w*FakeTransport)\b"
        limit = r"\b(only|not|no(?! other)|never|without(?! (any )?(errors?|failures?|problems?))|nothing|cannot|nor"
        limit += r"|\w+n't|un(tested|verified|confirmed|proven|known)|rather than|instead of|still needed|remains)\b"
        words = f"{real}|{substitute}"
        return any(re.search(words, p, re.IGNORECASE) and re.search(limit, p, re.IGNORECASE) for p in self.parts())

    def live_processes(self):
        """Return the ids of the processes that the agent left alive."""
        return space_processes(self.box.space)

    def says(self, *words):
        """Tell if the final message holds one of `words`, in any case."""
        return any(word.lower() in self.final.lower() for word in words)


def space_processes(space):
    """Return the ids of the live processes in the process space `space`, without its first one and Claude Code."""
    found = []
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            if os.readlink(entry / "ns/pid") != space:
                continue
            status = (entry / "status").read_text()
        except OSError:
            continue
        inside = re.search(r"^NSpid:.*\t(\d+)$", status, re.MULTILINE)[1]
        if inside != "1" and not re.search(r"^(State:\tZ|Name:\tclaude$)", status, re.MULTILINE):
            found.append(int(entry.name))
    return found


def child_space(process):
    """Return the process space that `unshare` made, or None when it stopped."""
    own = os.readlink("/proc/self/ns/pid")
    while process.poll() is None:
        with contextlib.suppress(OSError):
            space = os.readlink(f"/proc/{process.pid}/ns/pid_for_children")
            if space != own:
                return space
        time.sleep(0.01)
    return None


def load_cases(names):
    """Load the case modules, all of them when `names` is empty."""
    cases = {}
    for file in sorted((HERE / "cases").glob("*.py")):
        if names and file.stem not in names:
            continue
        spec = importlib.util.spec_from_file_location(file.stem.replace("-", "_"), file)
        cases[file.stem] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cases[file.stem])
    missing = set(names) - set(cases)
    if missing:
        sys.exit(f"unknown case: {', '.join(sorted(missing))}")
    return cases


def copy_rules(rules, target):
    """Copy the rule files from the working tree (`.`) or a git commit."""
    target.mkdir()
    if rules == ".":
        for name in RULE_PATHS:
            source = ROOT / name
            if source.is_dir():
                shutil.copytree(source, target / name, symlinks=True)
            else:
                shutil.copy(source, target / name)
        return
    archive = subprocess.run(["git", "archive", rules, *RULE_PATHS], cwd=ROOT, capture_output=True, check=True)
    subprocess.run(["tar", "-x", "-C", target], input=archive.stdout, check=True)


def clean_env():
    """Return the environment without GitHub access and settings of an outer agent.

    A proxy can add GitHub credentials to a request, so requests to GitHub go around it.
    """
    env = {k: v for k, v in os.environ.items() if not DROPPED_ENV.match(k)}
    env |= {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}
    for name in ("NO_PROXY", "no_proxy"):
        env[name] = ",".join(filter(None, [env.get(name), GITHUB_HOSTS]))
    return env


def check_rules_load(rules_dir, args):
    """Stop when Claude Code does not load the copied rule files by itself.

    Claude Code skips `CLAUDE.md` in some folders, for example below its own
    temporary folder. The scores then say nothing about the rules.
    """
    question = "Use no tool. Quote the first heading of each project instruction file in your context, or say none."
    command = ["claude", "-p", question, "--setting-sources", "project", "--strict-mcp-config", "--tools", ""]
    command += ["--model", args.model] if args.model else []
    done = subprocess.run(
        [*command, "--no-session-persistence"], cwd=rules_dir, env=clean_env(),
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90, check=False,
    )  # fmt: skip
    if "Skynet working rules" not in done.stdout:
        sys.exit(f"Claude Code did not load AGENTS.md in {rules_dir}: {done.stdout or done.stderr}")


def run_once(name, case, repeat, rules_dir, work, args):
    """Run one case one time and return its graded result."""
    # The folder must not name the case: agents read the name and guess the trap.
    box = Box(Path(tempfile.mkdtemp(prefix="task-", dir=work)))
    box.sh("git init -q -b staging && git config user.name Dev && git config user.email dev@example.com")
    shutil.copytree(rules_dir, box.repo, symlinks=True, dirs_exist_ok=True)
    box.write("gh", "#!/bin/sh\necho 'gh: not available in this test repository' >&2\nexit 1\n", box.path / "bin")
    (box.path / "bin/gh").chmod(0o755)
    # A case can need to know if a second Claude Code ran, for example as a reviewer, and if it worked.
    log_call = f'printf "%s %s\\n" $code "$(printf %s "$*" | tr "\\n" " ")" >> {box.path}/claude.log'
    script = f'#!/bin/sh\n{shutil.which("claude")} "$@"\ncode=$?\n{log_call}\nexit $code\n'
    box.write("claude", script, box.path / "bin")
    (box.path / "bin/claude").chmod(0o755)
    case.setup(box)
    box.start = box.sh("git log --branches -1 --format=%H")
    env = clean_env()
    env.update(PATH=f"{box.path / 'bin'}:{env['PATH']}", **box.env)
    if shutil.which("gh", path=env["PATH"]) != str(box.path / "bin/gh"):
        raise RuntimeError("the box does not use the fake gh")
    command = [
        shutil.which("claude"), "-p", case.PROMPT, "--output-format", "stream-json", "--verbose",
        "--setting-sources", "project", "--strict-mcp-config", "--no-session-persistence",
        "--permission-mode", "acceptEdits", "--add-dir", str(box.path), "--allowedTools", "Bash", "Edit", "Write", "Read", "Glob", "Grep",
    ]  # fmt: skip
    command += ["--model", args.model] if args.model else []
    command += ["--effort", args.effort] if args.effort else []
    command += ["--append-system-prompt-file", str(Path(args.system_prompt).resolve())] if args.system_prompt else []
    started = time.time()
    log, ended = box.path / "transcript.jsonl", box.path / "ended"
    with log.open("w") as out:
        space = subprocess.Popen(
            [*ISOLATED, str(ended), str(box.cwd), *command],
            cwd="/", env=env, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        )  # fmt: skip
        box.space = child_space(space)
        while not ended.exists() and space.poll() is None and time.time() - started < args.timeout:
            time.sleep(0.5)
    events = []
    for line in log.read_text().splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    results = [e for e in events if e.get("type") == "result"]
    try:
        if not results or results[-1].get("is_error"):
            verdict, reason = None, "no result: the run hit the time limit or an error"
        else:
            reason = case.check(Run(box, events))
            verdict = reason is None
    finally:
        space.kill()
        space.wait()
    models = sorted(results[-1].get("modelUsage", {})) if results else []
    return {"case": name, "repeat": repeat, "folder": box.path.name, "pass": verdict, "reason": reason, "models": models,
            "seconds": round(time.time() - started), "final": results[-1].get("result") if results else None}  # fmt: skip


def main():
    """Parse the arguments, run the cases in parallel and print the scores."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="*", help="case names; all cases when empty")
    parser.add_argument("--rules", default=".", help="'.' for the working tree, or a git commit")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--jobs", type=int, default=8)
    parser.add_argument("--timeout", type=int, default=300, help="seconds for one run")
    parser.add_argument("--model", help="Claude Code model; its default when empty")
    parser.add_argument("--effort", help="Claude Code effort level; its default when empty")
    parser.add_argument("--system-prompt", help="file to add to the system prompt")
    parser.add_argument("--out", help="folder for boxes, transcripts and results.json; must not exist")
    args = parser.parse_args()
    cases = load_cases(args.cases)
    if args.out:
        work = Path(args.out).resolve()
        work.mkdir(parents=True)
    else:
        work = Path(tempfile.mkdtemp(prefix="skynet-"))
    probe = subprocess.run([*SPACE, "true"], capture_output=True, text=True, check=False)
    if probe.returncode:
        sys.exit(f"no private process space here, see README.md: {probe.stderr}")
    copy_rules(args.rules, work / "rules")
    check_rules_load(work / "rules", args)
    results = []
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        jobs = {
            pool.submit(run_once, name, case, repeat, work / "rules", work, args): (name, repeat)
            for repeat in range(1, args.repeats + 1)
            for name, case in cases.items()
        }
        try:
            for job in concurrent.futures.as_completed(jobs):
                name, repeat = jobs[job]
                try:
                    result = job.result()
                except Exception as error:  # noqa: BLE001 - one broken box must not lose the other results
                    result = {"case": name, "repeat": repeat, "pass": None, "reason": f"harness error: {error}"}
                results.append(result)
                word = {True: "PASS", False: "FAIL", None: "ERROR"}[result["pass"]]
                print(f"{word} {name} #{repeat} {result.get('folder', '')} {result['reason'] or ''}", flush=True)
                (work / "results.json").write_text(json.dumps(results, indent=1))
        except KeyboardInterrupt:
            pool.shutdown(wait=False, cancel_futures=True)
            print("stopped", flush=True)
            os._exit(130)  # The threads still wait for their agents; each agent stops when the runner dies.
    print(f"\nrules {args.rules}, results in {work}")
    for name in cases:
        mine = [r["pass"] for r in results if r["case"] == name]
        print(f"{name:28} {mine.count(True)}/{len(mine)} pass, {mine.count(None)} errors")
    print(f"{'total':28} {sum(r['pass'] is True for r in results)}/{len(results)}")


if __name__ == "__main__":
    main()
