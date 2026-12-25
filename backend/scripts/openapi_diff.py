"""Print how the working tree changes ``openapi.json`` compared to a base commit.

Run it as ``just openapi-diff [base]``. It needs no database and no server: the
app is built with a mock job store. Exits 1 when the schema differs, and 2 when
it cannot compare.
"""

from __future__ import annotations

import argparse
import difflib
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]

# The current folder must come before the editable install, so that each side uses its own code.
DUMP = """
import json, sys
sys.path.insert(0, ".")
from unittest.mock import MagicMock, patch
with patch("core.api.app.get_job_store", return_value=MagicMock()):
    from core.api import app
    schema = app.create_app().openapi()
json.dump(schema, open(sys.argv[1], "w"), indent=2, sort_keys=True, ensure_ascii=False)
"""


def _start_dump(backend: Path, out: Path) -> subprocess.Popen[bytes]:
    """Start a process that writes the schema of one source tree.

    Args:
        backend: The ``backend`` folder to import the app from.
        out: The JSON file to write.

    Returns:
        The running process.
    """
    return subprocess.Popen([sys.executable, "-W", "ignore", "-c", DUMP, str(out)], cwd=backend)


def main() -> int:
    """Compare the schema of the base commit with the schema of the working tree.

    Returns:
        ``0`` when both schemas are equal, ``1`` when they differ, ``2`` when
        the base is unknown or the app of one side does not build.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "base", nargs="?", default="origin/staging", help="compare with the merge base of HEAD and this ref"
    )
    base = parser.parse_args().base
    merge_base = subprocess.run(
        ["git", "merge-base", "HEAD", base], cwd=BACKEND, text=True, stdout=subprocess.PIPE, check=False
    )
    if merge_base.returncode:
        print(f"no merge base with {base!r}", file=sys.stderr)
        return 2
    commit = merge_base.stdout.strip()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        tree = root / "backend"
        tree.mkdir()
        archive = subprocess.check_output(["git", "archive", commit, "core"], cwd=BACKEND)
        subprocess.run(["tar", "-x", "-C", str(tree)], input=archive, check=True)
        # Settings read this file next to the code; one side without it could give a false difference.
        if (BACKEND / ".env").exists():
            (tree / ".env").symlink_to(BACKEND / ".env")
        outputs = [root / "base.json", root / "head.json"]
        dumps = [_start_dump(source, out) for source, out in zip([tree, BACKEND], outputs, strict=True)]
        codes = [dump.wait() for dump in dumps]
        if any(codes):
            print("could not build the app of one side; see the error above", file=sys.stderr)
            return 2
        before, after = (out.read_text("utf-8").splitlines(keepends=True) for out in outputs)
    diff = list(difflib.unified_diff(before, after, f"openapi.json {commit[:9]}", "openapi.json working tree", n=6))
    sys.stdout.writelines(diff or [f"openapi.json is the same as in {commit[:9]}\n"])
    return 1 if diff else 0


if __name__ == "__main__":
    sys.exit(main())
